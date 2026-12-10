from dbbench.model import Engine, Level, Op
from dbbench.scenarios.base import Scenario, parse_times, snake_keys, sql_execute, sql_rows
from dbbench.scenarios.registry import register

INSERT = """
INSERT INTO customers
    (id, customer_type, first_name, last_name, company_name, email, phone, created_at)
VALUES (%(customer_id)s, %(customer_type)s, %(first_name)s, %(last_name)s, %(company_name)s,
        %(email)s, %(phone)s, %(created_at)s)
"""

CREATE = """
CREATE (:Customer {id: $customer_id, customerType: $customer_type, firstName: $first_name,
    lastName: $last_name, companyName: $company_name, email: $email, phone: $phone,
    createdAt: $created_at})
"""


@register
class C1RegisterCustomer(Scenario):
    """test-scenarios.md C1: one insert, including the unique e-mail check."""

    id = "C1"
    op = Op.CREATE
    level = Level.EASY
    title = "Register a customer"

    def setup(self, p: dict) -> dict:
        return parse_times(p, "created_at")

    def postgres(self, db, p: dict) -> int:
        return sql_execute(db, INSERT, p)

    mariadb = postgres

    def mongo(self, db, p: dict) -> int:
        doc = {
            "_id": p["customer_id"],
            "customerType": p["customer_type"],
            "firstName": p["first_name"],
            "lastName": p["last_name"],
            "companyName": p["company_name"],
            "email": p["email"],
            "phone": p["phone"],
            "createdAt": p["created_at"],
        }
        db["customers"].insert_one({k: v for k, v in doc.items() if v is not None})
        return 1

    def neo4j(self, db, p: dict) -> int:
        return db.execute(CREATE, p).nodes_created

    def check(self, engine: Engine, db, p: dict) -> object:
        """The stored customer, with SQL column names."""
        match engine:
            case Engine.POSTGRES | Engine.MARIADB:
                return sql_rows(db, "SELECT * FROM customers WHERE id = %(customer_id)s", p)
            case Engine.MONGO:
                return [snake_keys(db["customers"].find_one({"_id": p["customer_id"]}))]
            case Engine.NEO4J:
                rows = db.run("MATCH (c:Customer {id: $customer_id}) RETURN properties(c) AS c", p)
                return [snake_keys(r["c"]) for r in rows]
