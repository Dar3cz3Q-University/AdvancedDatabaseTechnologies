import json

from dbbench.model import Engine, Level, Op
from dbbench.scenarios.base import Scenario, parse_times, sql_execute, sql_rows
from dbbench.scenarios.registry import register

COLUMNS = (
    "id, vehicle_id, recorded_at, latitude, longitude, location, speed_mps, heading, telemetry"
)

INSERT_POSTGRES = f"""
INSERT INTO gps_positions ({COLUMNS})
VALUES (%(gps_id)s, %(vehicle_id)s, %(recorded_at)s, %(latitude)s, %(longitude)s,
        ST_GeogFromText(%(wkt)s), %(speed_mps)s, %(heading)s, CAST(%(telemetry_json)s AS jsonb))
"""

INSERT_MARIADB = f"""
INSERT INTO gps_positions ({COLUMNS})
VALUES (%(gps_id)s, %(vehicle_id)s, %(recorded_at)s, %(latitude)s, %(longitude)s,
        ST_GeomFromText(%(wkt)s, 4326), %(speed_mps)s, %(heading)s, %(telemetry_json)s)
"""

CREATE = """
MATCH (v:Vehicle {id: $vehicle_id})
CREATE (v)-[:REPORTED]->(:GpsPosition {id: $gps_id, recordedAt: $recorded_at,
    location: point({longitude: $longitude, latitude: $latitude}), speedMps: $speed_mps,
    heading: $heading, telemetry: $telemetry_json})
"""

# check: the stored position; longitude / latitude are read from the spatial point
CHECK_SQL = """
SELECT id, vehicle_id, recorded_at, {x} AS longitude, {y} AS latitude, speed_mps, heading,
       telemetry
FROM gps_positions WHERE id = %(gps_id)s
"""
CHECK_POSTGRES = CHECK_SQL.format(x="ST_X(location::geometry)", y="ST_Y(location::geometry)")
CHECK_MARIADB = CHECK_SQL.format(x="ST_X(location)", y="ST_Y(location)")
CHECK_NEO4J = """
MATCH (v:Vehicle)-[:REPORTED]->(g:GpsPosition {id: $gps_id})
RETURN g.id AS id, v.id AS vehicle_id, g.recordedAt AS recorded_at,
       g.location.longitude AS longitude, g.location.latitude AS latitude,
       g.speedMps AS speed_mps, g.heading AS heading, g.telemetry AS telemetry
"""


@register
class C4RecordGpsPosition(Scenario):
    """test-scenarios.md C4: one GPS position with a spatial point and telemetry JSON – a row,
    a document with a GeoJSON point, or a node plus a relationship from the vehicle."""

    id = "C4"
    op = Op.CREATE
    level = Level.EASY
    title = "Record a GPS position"

    def setup(self, p: dict) -> dict:
        p = parse_times(p, "recorded_at")
        p["wkt"] = f"POINT({p['longitude']!r} {p['latitude']!r})"
        p["telemetry_json"] = json.dumps(p["telemetry"])  # as in the CSV (JSON text)
        return p

    def postgres(self, db, p: dict) -> int:
        return sql_execute(db, INSERT_POSTGRES, p)

    def mariadb(self, db, p: dict) -> int:
        return sql_execute(db, INSERT_MARIADB, p)

    def mongo(self, db, p: dict) -> int:
        db["gpsPositions"].insert_one(
            {
                "_id": p["gps_id"],
                "vehicleId": p["vehicle_id"],
                "recordedAt": p["recorded_at"],
                "speedMps": p["speed_mps"],
                "heading": p["heading"],
                "telemetry": p["telemetry"],
                "location": {"type": "Point", "coordinates": [p["longitude"], p["latitude"]]},
            }
        )
        return 1

    def neo4j(self, db, p: dict) -> int:
        return db.execute(CREATE, p).nodes_created

    def check(self, engine: Engine, db, p: dict) -> object:
        match engine:
            case Engine.POSTGRES:
                rows = sql_rows(db, CHECK_POSTGRES, p)
            case Engine.MARIADB:
                rows = sql_rows(db, CHECK_MARIADB, p)
            case Engine.MONGO:
                g = db["gpsPositions"].find_one({"_id": p["gps_id"]})
                rows = [
                    {
                        "id": g["_id"],
                        "vehicle_id": g["vehicleId"],
                        "recorded_at": g["recordedAt"],
                        "longitude": g["location"]["coordinates"][0],
                        "latitude": g["location"]["coordinates"][1],
                        "speed_mps": g["speedMps"],
                        "heading": g["heading"],
                        "telemetry": g["telemetry"],
                    }
                ]
            case Engine.NEO4J:
                rows = db.run(CHECK_NEO4J, p)
        for row in rows:  # JSON text (MariaDB, Neo4j) → the same value as jsonb / a document
            if isinstance(row["telemetry"], str):
                row["telemetry"] = json.loads(row["telemetry"])
        return rows
