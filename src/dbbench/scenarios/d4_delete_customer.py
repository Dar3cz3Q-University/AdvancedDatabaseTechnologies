from dbbench.model import Engine, Level, Op
from dbbench.scenarios.base import Scenario, sql_execute, sql_rows
from dbbench.scenarios.registry import register

# ON DELETE CASCADE: customer → shipments → tracking events
DELETE = "DELETE FROM customers WHERE id = %(customer_id)s"

DELETE_NEO4J = """
MATCH (c:Customer {id: $customer_id})
CALL (c) {
    MATCH (c)-[:SENT]->(s:Shipment)
    CALL (s) {
        MATCH (s)-[:HAS_EVENT]->(e:TrackingEvent)
        DETACH DELETE e
    }
    DETACH DELETE s
}
DETACH DELETE c
RETURN count(*) AS n
"""

CHECK_SQL = """
SELECT (SELECT count(*) FROM customers WHERE id = %(customer_id)s) AS customers,
       (SELECT count(*) FROM shipments WHERE sender_id = %(customer_id)s) AS shipments
"""
CHECK_NEO4J = """
RETURN COUNT { (:Customer {id: $customer_id}) } AS customers,
       COUNT { (:Customer {id: $customer_id})-[:SENT]->() } AS shipments
"""


@register
class D4DeleteCustomer(Scenario):
    """test-scenarios.md D4: an individual customer with 10–50 shipments and their events – a
    two-level cascade declared in the schema (SQL), written in the application (MongoDB
    transaction), or nested DETACH DELETE (Neo4j). Returns 1 (the customer) in every engine."""

    id = "D4"
    op = Op.DELETE
    level = Level.MEDIUM
    title = "Delete a customer with all their shipments"

    def postgres(self, db, p: dict) -> int:
        return sql_execute(db, DELETE, p)

    mariadb = postgres

    def mongo(self, db, p: dict) -> int:
        with db.client.start_session() as session, session.start_transaction():
            db["shipments"].delete_many({"senderId": p["customer_id"]}, session=session)
            result = db["customers"].delete_one({"_id": p["customer_id"]}, session=session)
        return result.deleted_count

    def neo4j(self, db, p: dict) -> int:
        return db.run(DELETE_NEO4J, p)[0]["n"]

    def check(self, engine: Engine, db, p: dict) -> object:
        """What is left of the customer (all 0)."""
        match engine:
            case Engine.POSTGRES | Engine.MARIADB:
                return sql_rows(db, CHECK_SQL, p)
            case Engine.MONGO:
                customer = p["customer_id"]
                return [
                    {
                        "customers": db["customers"].count_documents({"_id": customer}),
                        "shipments": db["shipments"].count_documents({"senderId": customer}),
                    }
                ]
            case Engine.NEO4J:
                return db.run(CHECK_NEO4J, p)
