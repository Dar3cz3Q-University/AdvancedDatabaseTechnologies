from datetime import timedelta

from dbbench.model import Engine, Level, Op
from dbbench.scenarios.base import (
    BATCH,
    Scenario,
    mongo_delete_batches,
    parse_times,
    sql_delete_batches,
    sql_rows,
)
from dbbench.scenarios.registry import register

# batches of BATCH rows, each committed (test-scenarios.md §3)
DELETE_POSTGRES = f"""
DELETE FROM gps_positions WHERE id IN (
    SELECT id FROM gps_positions WHERE recorded_at < %(cutoff)s LIMIT {BATCH})
"""
DELETE_MARIADB = f"DELETE FROM gps_positions WHERE recorded_at < %(cutoff)s LIMIT {BATCH}"
DELETE_NEO4J = f"""
MATCH (g:GpsPosition) WHERE g.recordedAt < $cutoff
CALL (g) {{ DETACH DELETE g }} IN TRANSACTIONS OF {BATCH} ROWS
RETURN count(*) AS n
"""

# check: nothing older is left, and the next day (the next call's rows) is untouched
CHECK_SQL = """
SELECT (SELECT count(*) FROM gps_positions WHERE recorded_at < %(cutoff)s) AS older,
       (SELECT count(*) FROM gps_positions
        WHERE recorded_at >= %(cutoff)s AND recorded_at < %(next_cutoff)s) AS next_day
"""
CHECK_NEO4J = """
RETURN COUNT { (g:GpsPosition) WHERE g.recordedAt < $cutoff } AS older,
       COUNT { (g:GpsPosition) WHERE g.recordedAt >= $cutoff AND g.recordedAt < $next_cutoff }
           AS next_day
"""


@register
class D2PurgeGps(Scenario):
    """test-scenarios.md D2: delete the GPS positions recorded before the cutoff (each call the
    next oldest day, ~2 %) in batches of 10,000. Returns the deleted positions."""

    id = "D2"
    op = Op.DELETE
    level = Level.ADVANCED
    title = "Purge old GPS positions"
    warmup = 2  # the pool has 8 days: 2 + 3 runs × 2
    iterations = 2

    def setup(self, p: dict) -> dict:
        p = parse_times(p, "cutoff")
        p["next_cutoff"] = p["cutoff"] + timedelta(days=1)
        return p

    def postgres(self, db, p: dict) -> int:
        return sql_delete_batches(db, DELETE_POSTGRES, p)

    def mariadb(self, db, p: dict) -> int:
        return sql_delete_batches(db, DELETE_MARIADB, p)

    def mongo(self, db, p: dict) -> int:
        return mongo_delete_batches(db["gpsPositions"], {"recordedAt": {"$lt": p["cutoff"]}})

    def neo4j(self, db, p: dict) -> int:
        return db.run(DELETE_NEO4J, p)[0]["n"]

    def check(self, engine: Engine, db, p: dict) -> object:
        match engine:
            case Engine.POSTGRES | Engine.MARIADB:
                return sql_rows(db, CHECK_SQL, p)
            case Engine.MONGO:
                gps = db["gpsPositions"]
                return [
                    {
                        "older": gps.count_documents({"recordedAt": {"$lt": p["cutoff"]}}),
                        "next_day": gps.count_documents(
                            {"recordedAt": {"$gte": p["cutoff"], "$lt": p["next_cutoff"]}}
                        ),
                    }
                ]
            case Engine.NEO4J:
                return db.run(CHECK_NEO4J, p)
