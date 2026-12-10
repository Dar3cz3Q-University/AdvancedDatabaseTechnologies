from datetime import timedelta

from dbbench.datagen.params import D3_SLICE_DAYS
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

# batches of BATCH shipments, each committed (test-scenarios.md §3); ON DELETE CASCADE removes
# their tracking events (the row count is the shipments only, as SQL reports it)
DELETE_POSTGRES = f"""
DELETE FROM shipments WHERE id IN (
    SELECT id FROM shipments
    WHERE status = 'PICKED_UP' AND updated_at < %(cutoff)s LIMIT {BATCH})
"""
DELETE_MARIADB = f"""
DELETE FROM shipments WHERE status = 'PICKED_UP' AND updated_at < %(cutoff)s LIMIT {BATCH}
"""
DELETE_NEO4J = f"""
MATCH (s:Shipment) WHERE s.status = 'PICKED_UP' AND s.updatedAt < $cutoff
CALL (s) {{
    CALL (s) {{
        MATCH (s)-[:HAS_EVENT]->(e:TrackingEvent)
        DETACH DELETE e
    }}
    DETACH DELETE s
}} IN TRANSACTIONS OF {BATCH} ROWS
RETURN count(*) AS n
"""

# check: nothing older is left, and the next slice (the next call's rows) is untouched
CHECK_SQL = """
SELECT (SELECT count(*) FROM shipments
        WHERE status = 'PICKED_UP' AND updated_at < %(cutoff)s) AS older,
       (SELECT count(*) FROM shipments
        WHERE status = 'PICKED_UP' AND updated_at >= %(cutoff)s
          AND updated_at < %(next_cutoff)s) AS next_slice
"""
CHECK_NEO4J = """
RETURN COUNT { (s:Shipment) WHERE s.status = 'PICKED_UP' AND s.updatedAt < $cutoff } AS older,
       COUNT { (s:Shipment) WHERE s.status = 'PICKED_UP' AND s.updatedAt >= $cutoff
                                  AND s.updatedAt < $next_cutoff } AS next_slice
"""


@register
class D3ArchiveShipments(Scenario):
    """test-scenarios.md D3: delete the PICKED_UP shipments last updated before the cutoff
    (each call the next 10 days, ~2 %) with their tracking events, in batches of 10,000 –
    a cascade, embedded events, or DETACH DELETE of the event nodes. Returns the deleted
    shipments in every engine."""

    id = "D3"
    op = Op.DELETE
    level = Level.ADVANCED
    title = "Archive old picked-up shipments"
    warmup = 2  # the pool has 8 slices: 2 + 3 runs × 2
    iterations = 2

    def setup(self, p: dict) -> dict:
        p = parse_times(p, "cutoff")
        p["next_cutoff"] = p["cutoff"] + timedelta(days=D3_SLICE_DAYS)
        return p

    def postgres(self, db, p: dict) -> int:
        return sql_delete_batches(db, DELETE_POSTGRES, p)

    def mariadb(self, db, p: dict) -> int:
        return sql_delete_batches(db, DELETE_MARIADB, p)

    def mongo(self, db, p: dict) -> int:  # events are embedded: nothing else to delete
        query = {"status": "PICKED_UP", "updatedAt": {"$lt": p["cutoff"]}}
        return mongo_delete_batches(db["shipments"], query)

    def neo4j(self, db, p: dict) -> int:
        return db.run(DELETE_NEO4J, p)[0]["n"]

    def check(self, engine: Engine, db, p: dict) -> object:
        match engine:
            case Engine.POSTGRES | Engine.MARIADB:
                return sql_rows(db, CHECK_SQL, p)
            case Engine.MONGO:
                shipments = db["shipments"]
                return [
                    {
                        "older": shipments.count_documents(
                            {"status": "PICKED_UP", "updatedAt": {"$lt": p["cutoff"]}}
                        ),
                        "next_slice": shipments.count_documents(
                            {
                                "status": "PICKED_UP",
                                "updatedAt": {"$gte": p["cutoff"], "$lt": p["next_cutoff"]},
                            }
                        ),
                    }
                ]
            case Engine.NEO4J:
                return db.run(CHECK_NEO4J, p)
