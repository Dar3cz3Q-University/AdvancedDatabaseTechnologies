from dbbench.model import Engine, Level, Op
from dbbench.scenarios.base import Scenario, sql_execute, sql_rows
from dbbench.scenarios.registry import register

# The foreign keys from shipments are the check (the delete fails while the locker is used);
# ON DELETE CASCADE removes its compartments and route stops.
DELETE = "DELETE FROM lockers WHERE id = %(locker_id)s"

DELETE_NEO4J = """
MATCH (l:Locker {id: $locker_id})
WHERE NOT EXISTS { (:Shipment)-[:FROM|TO]->(l) }
CALL (l) {
    MATCH (l)-[:HAS_COMPARTMENT]->(c:Compartment)
    DETACH DELETE c
}
DETACH DELETE l
RETURN count(*) AS n
"""

CHECK_SQL = """
SELECT (SELECT count(*) FROM lockers WHERE id = %(locker_id)s) AS lockers,
       (SELECT count(*) FROM compartments WHERE locker_id = %(locker_id)s) AS compartments,
       (SELECT count(*) FROM route_stops WHERE locker_id = %(locker_id)s) AS route_stops
"""
CHECK_NEO4J = """
RETURN COUNT { (:Locker {id: $locker_id}) } AS lockers,
       COUNT { (:Locker {id: $locker_id})-[:HAS_COMPARTMENT]->() } AS compartments,
       COUNT { ()-[:STOP]->(:Locker {id: $locker_id}) } AS route_stops
"""


@register
class D6RemoveUnusedLocker(Scenario):
    """test-scenarios.md D6: delete a locker no shipment uses, with its compartments and route
    stops. SQL checks through foreign keys; MongoDB and Neo4j check explicitly."""

    id = "D6"
    op = Op.DELETE
    level = Level.EASY
    title = "Remove an unused locker"
    warmup = 4  # the pool has 40 unused lockers: 4 + 3 runs × 12
    iterations = 12

    def postgres(self, db, p: dict) -> int:
        return sql_execute(db, DELETE, p)

    mariadb = postgres

    def mongo(self, db, p: dict) -> int:
        locker = p["locker_id"]
        used = db["shipments"].find_one(
            {"$or": [{"sourceLockerId": locker}, {"targetLockerId": locker}]}, {"_id": 1}
        )
        if used is not None:
            return 0
        deleted = db["lockers"].delete_one({"_id": locker}).deleted_count  # compartments embedded
        db["routes"].update_many(
            {"stops.lockerId": locker}, {"$pull": {"stops": {"lockerId": locker}}}
        )
        return deleted

    def neo4j(self, db, p: dict) -> int:
        return db.run(DELETE_NEO4J, p)[0]["n"]

    def check(self, engine: Engine, db, p: dict) -> object:
        """What is left of the locker (all 0)."""
        match engine:
            case Engine.POSTGRES | Engine.MARIADB:
                return sql_rows(db, CHECK_SQL, p)
            case Engine.MONGO:
                locker = p["locker_id"]
                return [
                    {
                        "lockers": db["lockers"].count_documents({"_id": locker}),
                        "compartments": 0,  # embedded: deleted with the locker
                        "route_stops": db["routes"].count_documents({"stops.lockerId": locker}),
                    }
                ]
            case Engine.NEO4J:
                return db.run(CHECK_NEO4J, p)
