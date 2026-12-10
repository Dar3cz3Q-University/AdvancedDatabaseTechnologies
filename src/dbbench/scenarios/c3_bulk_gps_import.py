import json
from datetime import UTC
from functools import cache

from dbbench.datagen.params import expand_gps_batch
from dbbench.model import Engine, Level, Op
from dbbench.scenarios.base import Scenario, sql_rows
from dbbench.scenarios.registry import register

CHUNK = 1_000  # rows per INSERT / insertMany / UNWIND, each committed

COLUMNS = (
    "id, vehicle_id, recorded_at, latitude, longitude, location, speed_mps, heading, telemetry"
)
ROW = {
    Engine.POSTGRES: "(%s, %s, %s, %s, %s, ST_GeogFromText(%s), %s, %s, CAST(%s AS jsonb))",
    Engine.MARIADB: "(%s, %s, %s, %s, %s, ST_GeomFromText(%s, 4326), %s, %s, %s)",
}

CREATE = """
UNWIND $rows AS row
MATCH (v:Vehicle {id: row.vehicle_id})
CREATE (v)-[:REPORTED]->(:GpsPosition {id: row.id, recordedAt: row.recorded_at,
    location: point({longitude: row.longitude, latitude: row.latitude}),
    speedMps: row.speed_mps, heading: row.heading, telemetry: row.telemetry})
"""

# check: what is stored in the batch's id range
CHECK_SQL = """
SELECT count(*) AS positions, count(DISTINCT vehicle_id) AS vehicles,
       min(recorded_at) AS first_at, max(recorded_at) AS last_at
FROM gps_positions WHERE id BETWEEN %(first_id)s AND %(last_id)s
"""
CHECK_NEO4J = """
MATCH (v:Vehicle)-[:REPORTED]->(g:GpsPosition)
WHERE g.id >= $first_id AND g.id <= $last_id
RETURN count(g) AS positions, count(DISTINCT v) AS vehicles,
       min(g.recordedAt) AS first_at, max(g.recordedAt) AS last_at
"""


@cache
def insert_sql(engine: Engine, rows: int) -> str:
    """One multi-row INSERT with positional parameters."""
    return f"INSERT INTO gps_positions ({COLUMNS}) VALUES " + ", ".join([ROW[engine]] * rows)


@register
class C3BulkGpsImport(Scenario):
    """test-scenarios.md C3: 10,000 GPS positions (50 vehicles × 200 points) in chunks of 1,000
    – multi-row INSERT, insertMany, or UNWIND … CREATE. The rows are built in setup (not
    timed) in the form each engine takes. Returns 10,000 in every engine."""

    id = "C3"
    op = Op.CREATE
    level = Level.ADVANCED
    title = "Bulk import of GPS positions"
    warmup = 1  # the pool has 16 batches: 1 + 3 runs × 5
    iterations = 5

    def setup(self, p: dict) -> dict:
        rows = expand_gps_batch(p)
        for row in rows:  # naive UTC from the generator; Neo4j needs an aware datetime
            row["recorded_at"] = row["recorded_at"].replace(tzinfo=UTC)
        chunks = [rows[i : i + CHUNK] for i in range(0, len(rows), CHUNK)]
        columns = [c.strip() for c in COLUMNS.split(",")]
        return {
            "first_id": rows[0]["id"],
            "last_id": rows[-1]["id"],
            "sql": [[row[c] for row in chunk for c in columns] for chunk in chunks],
            "sql_rows": [len(chunk) for chunk in chunks],
            "documents": [[_document(row) for row in chunk] for chunk in chunks],
            "nodes": chunks,
        }

    def postgres(self, db, p: dict) -> int:
        return self._sql(db, p, Engine.POSTGRES)

    def mariadb(self, db, p: dict) -> int:
        return self._sql(db, p, Engine.MARIADB)

    def _sql(self, db, p: dict, engine: Engine) -> int:
        count = 0
        cur = db.cursor()
        for values, rows in zip(p["sql"], p["sql_rows"], strict=True):
            cur.execute(insert_sql(engine, rows), values)
            count += cur.rowcount
            db.commit()
        cur.close()
        return count

    def mongo(self, db, p: dict) -> int:
        return sum(
            len(db["gpsPositions"].insert_many(docs).inserted_ids) for docs in p["documents"]
        )

    def neo4j(self, db, p: dict) -> int:
        return sum(db.execute(CREATE, {"rows": rows}).nodes_created for rows in p["nodes"])

    def check(self, engine: Engine, db, p: dict) -> object:
        ids = {"first_id": p["first_id"], "last_id": p["last_id"]}
        match engine:
            case Engine.POSTGRES | Engine.MARIADB:
                return sql_rows(db, CHECK_SQL, ids)
            case Engine.MONGO:
                return list(
                    db["gpsPositions"].aggregate(
                        [
                            {"$match": {"_id": {"$gte": ids["first_id"], "$lte": ids["last_id"]}}},
                            {
                                "$group": {
                                    "_id": None,
                                    "positions": {"$sum": 1},
                                    "vehicles": {"$addToSet": "$vehicleId"},
                                    "first_at": {"$min": "$recordedAt"},
                                    "last_at": {"$max": "$recordedAt"},
                                }
                            },
                            {
                                "$project": {
                                    "_id": 0,
                                    "positions": 1,
                                    "vehicles": {"$size": "$vehicles"},
                                    "first_at": 1,
                                    "last_at": 1,
                                }
                            },
                        ]
                    )
                )
            case Engine.NEO4J:
                return db.run(CHECK_NEO4J, ids)


def _document(row: dict) -> dict:
    return {
        "_id": row["id"],
        "vehicleId": row["vehicle_id"],
        "recordedAt": row["recorded_at"],
        "speedMps": row["speed_mps"],
        "heading": row["heading"],
        "telemetry": json.loads(row["telemetry"]),
        "location": {"type": "Point", "coordinates": [row["longitude"], row["latitude"]]},
    }
