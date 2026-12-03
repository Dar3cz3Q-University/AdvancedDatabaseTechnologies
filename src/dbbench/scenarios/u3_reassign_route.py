from dbbench.model import Engine, Level, Op
from dbbench.scenarios.base import Scenario, sql_execute, sql_rows
from dbbench.scenarios.registry import register

UPDATE = """
UPDATE routes SET driver_id = %(driver_id)s, vehicle_id = %(vehicle_id)s
WHERE id = %(route_id)s AND status = 'PLANNED'
"""

# the old DRIVEN_BY / USES relationships are deleted, new ones created
REWIRE = """
MATCH (r:Route {id: $route_id}) WHERE r.status = 'PLANNED'
MATCH (d:Driver {id: $driver_id})
MATCH (v:Vehicle {id: $vehicle_id})
CALL (r) {
    MATCH (r)-[old:DRIVEN_BY|USES]->()
    DELETE old
}
CREATE (r)-[:DRIVEN_BY]->(d), (r)-[:USES]->(v)
RETURN count(*) AS n
"""

CHECK_SQL = "SELECT id, driver_id, vehicle_id, status FROM routes WHERE id = %(route_id)s"
# one row per (driver, vehicle) pair: a relationship left behind shows up as an extra row
CHECK_NEO4J = """
MATCH (r:Route {id: $route_id})
OPTIONAL MATCH (r)-[:DRIVEN_BY]->(d:Driver)
OPTIONAL MATCH (r)-[:USES]->(v:Vehicle)
RETURN r.id AS id, d.id AS driver_id, v.id AS vehicle_id, r.status AS status
ORDER BY driver_id, vehicle_id
"""


@register
class U3ReassignRoute(Scenario):
    """test-scenarios.md U3: another driver and vehicle for a PLANNED route – two foreign keys
    (SQL), two fields (MongoDB), or two relationships replaced (Neo4j)."""

    id = "U3"
    op = Op.UPDATE
    level = Level.EASY
    title = "Reassign route driver & vehicle"

    def postgres(self, db, p: dict) -> int:
        return sql_execute(db, UPDATE, p)

    mariadb = postgres

    def mongo(self, db, p: dict) -> int:
        result = db["routes"].update_one(
            {"_id": p["route_id"], "status": "PLANNED"},
            {"$set": {"driverId": p["driver_id"], "vehicleId": p["vehicle_id"]}},
        )
        return result.modified_count

    def neo4j(self, db, p: dict) -> int:
        return db.run(REWIRE, p)[0]["n"]

    def check(self, engine: Engine, db, p: dict) -> object:
        match engine:
            case Engine.POSTGRES | Engine.MARIADB:
                return sql_rows(db, CHECK_SQL, p)
            case Engine.MONGO:
                r = db["routes"].find_one({"_id": p["route_id"]})
                return [
                    {
                        "id": r["_id"],
                        "driver_id": r.get("driverId"),
                        "vehicle_id": r.get("vehicleId"),
                        "status": r["status"],
                    }
                ]
            case Engine.NEO4J:
                return db.run(CHECK_NEO4J, p)
