from dbbench.model import Engine, Level, Op
from dbbench.scenarios.base import Scenario, sql_execute, sql_rows
from dbbench.scenarios.registry import register

# ON DELETE CASCADE removes the shipment's CREATED event
DELETE = """
DELETE FROM shipments WHERE tracking_number = %(tracking_number)s AND status = 'CREATED'
"""

DELETE_NEO4J = """
MATCH (s:Shipment {trackingNumber: $tracking_number}) WHERE s.status = 'CREATED'
CALL (s) {
    MATCH (s)-[:HAS_EVENT]->(e:TrackingEvent)
    DETACH DELETE e
}
DETACH DELETE s
RETURN count(*) AS n
"""

CHECK_SQL = (
    "SELECT count(*) AS shipments FROM shipments WHERE tracking_number = %(tracking_number)s"
)
CHECK_NEO4J = """
RETURN COUNT { (:Shipment {trackingNumber: $tracking_number}) } AS shipments
"""


@register
class D1CancelShipment(Scenario):
    """test-scenarios.md D1: delete a shipment that is still CREATED, with its single event –
    a cascade (SQL), one document (MongoDB), or two nodes (Neo4j)."""

    id = "D1"
    op = Op.DELETE
    level = Level.EASY
    title = "Cancel a shipment before drop-off"

    def postgres(self, db, p: dict) -> int:
        return sql_execute(db, DELETE, p)

    mariadb = postgres

    def mongo(self, db, p: dict) -> int:
        result = db["shipments"].delete_one(
            {"trackingNumber": p["tracking_number"], "status": "CREATED"}
        )
        return result.deleted_count

    def neo4j(self, db, p: dict) -> int:
        return db.run(DELETE_NEO4J, p)[0]["n"]

    def check(self, engine: Engine, db, p: dict) -> object:
        """Shipments left with the tracking number (0)."""
        match engine:
            case Engine.POSTGRES | Engine.MARIADB:
                return sql_rows(db, CHECK_SQL, p)
            case Engine.MONGO:
                n = db["shipments"].count_documents({"trackingNumber": p["tracking_number"]})
                return [{"shipments": n}]
            case Engine.NEO4J:
                return db.run(CHECK_NEO4J, p)
