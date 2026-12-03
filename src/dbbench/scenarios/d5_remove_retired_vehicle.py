from dbbench.model import Engine, Level, Op
from dbbench.scenarios.base import BATCH, Scenario, sql_delete_batches, sql_execute, sql_rows
from dbbench.scenarios.registry import register

# GPS history in batches of BATCH rows, each committed (test-scenarios.md §3);
# then the vehicle: ON DELETE SET NULL clears routes.vehicle_id
DELETE_GPS_POSTGRES = f"""
DELETE FROM gps_positions WHERE id IN (
    SELECT id FROM gps_positions WHERE vehicle_id = %(vehicle_id)s LIMIT {BATCH})
"""
DELETE_GPS_MARIADB = f"DELETE FROM gps_positions WHERE vehicle_id = %(vehicle_id)s LIMIT {BATCH}"
DELETE_VEHICLE = "DELETE FROM vehicles WHERE id = %(vehicle_id)s"

DELETE_GPS_NEO4J = f"""
MATCH (:Vehicle {{id: $vehicle_id}})-[:REPORTED]->(g:GpsPosition)
CALL (g) {{ DETACH DELETE g }} IN TRANSACTIONS OF {BATCH} ROWS
RETURN count(*) AS n
"""
# DETACH DELETE also removes the USES relationships of its routes
DELETE_VEHICLE_NEO4J = "MATCH (v:Vehicle {id: $vehicle_id}) DETACH DELETE v RETURN count(*) AS n"

CHECK_SQL = """
SELECT (SELECT count(*) FROM vehicles WHERE id = %(vehicle_id)s) AS vehicles,
       (SELECT count(*) FROM gps_positions WHERE vehicle_id = %(vehicle_id)s) AS gps_positions,
       (SELECT count(*) FROM routes WHERE vehicle_id = %(vehicle_id)s) AS routes
"""
CHECK_NEO4J = """
RETURN COUNT { (:Vehicle {id: $vehicle_id}) } AS vehicles,
       COUNT { (:Vehicle {id: $vehicle_id})-[:REPORTED]->() } AS gps_positions,
       COUNT { (:Route)-[:USES]->(:Vehicle {id: $vehicle_id}) } AS routes
"""


@register
class D5RemoveRetiredVehicle(Scenario):
    """test-scenarios.md D5: a RETIRED vehicle with its whole GPS history (deleted in batches)
    and without its routes losing more than the vehicle reference. Returns the GPS positions
    + 1 (the vehicle) in every engine."""

    id = "D5"
    op = Op.DELETE
    level = Level.MEDIUM
    title = "Remove a retired vehicle with its GPS history"
    warmup = 2  # the pool has 8 retired vehicles: 2 + 3 runs × 2
    iterations = 2

    def postgres(self, db, p: dict) -> int:
        return sql_delete_batches(db, DELETE_GPS_POSTGRES, p) + sql_execute(db, DELETE_VEHICLE, p)

    def mariadb(self, db, p: dict) -> int:
        return sql_delete_batches(db, DELETE_GPS_MARIADB, p) + sql_execute(db, DELETE_VEHICLE, p)

    def mongo(self, db, p: dict) -> int:
        vehicle = p["vehicle_id"]
        gps = db["gpsPositions"]
        deleted = 0
        while True:
            ids = [doc["_id"] for doc in gps.find({"vehicleId": vehicle}, {"_id": 1}).limit(BATCH)]
            if ids:
                deleted += gps.delete_many({"_id": {"$in": ids}}).deleted_count
            if len(ids) < BATCH:
                break
        with db.client.start_session() as session, session.start_transaction():
            db["routes"].update_many(
                {"vehicleId": vehicle}, {"$unset": {"vehicleId": ""}}, session=session
            )
            result = db["vehicles"].delete_one({"_id": vehicle}, session=session)
        return deleted + result.deleted_count

    def neo4j(self, db, p: dict) -> int:
        return db.run(DELETE_GPS_NEO4J, p)[0]["n"] + db.run(DELETE_VEHICLE_NEO4J, p)[0]["n"]

    def check(self, engine: Engine, db, p: dict) -> object:
        """What is left of the vehicle (all 0)."""
        match engine:
            case Engine.POSTGRES | Engine.MARIADB:
                return sql_rows(db, CHECK_SQL, p)
            case Engine.MONGO:
                vehicle = p["vehicle_id"]
                return [
                    {
                        "vehicles": db["vehicles"].count_documents({"_id": vehicle}),
                        "gps_positions": db["gpsPositions"].count_documents({"vehicleId": vehicle}),
                        "routes": db["routes"].count_documents({"vehicleId": vehicle}),
                    }
                ]
            case Engine.NEO4J:
                return db.run(CHECK_NEO4J, p)
