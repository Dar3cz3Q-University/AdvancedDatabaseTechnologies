from datetime import UTC, date, datetime, timedelta

from dbbench.datagen.spec import STOP_INTERVAL_S
from dbbench.model import Engine, Level, Op
from dbbench.scenarios.base import Scenario, sql_rows, sql_run
from dbbench.scenarios.geo import EARTH_RADIUS_M, cypher_distance, mongo_distance
from dbbench.scenarios.registry import register

STOP_MINUTES = STOP_INTERVAL_S // 60

# an ACTIVE driver / vehicle of the depot without a route that day (the lowest id)
FREE_DRIVER = """
SELECT d.id FROM drivers d
WHERE d.depot_id = %(depot_id)s AND d.status = 'ACTIVE'
  AND NOT EXISTS (SELECT 1 FROM routes r WHERE r.driver_id = d.id AND r.route_date = %(route_date)s)
ORDER BY d.id LIMIT 1
"""
FREE_VEHICLE = """
SELECT v.id FROM vehicles v
WHERE v.depot_id = %(depot_id)s AND v.status = 'ACTIVE'
  AND NOT EXISTS (SELECT 1 FROM routes r
                  WHERE r.vehicle_id = v.id AND r.route_date = %(route_date)s)
ORDER BY v.id LIMIT 1
"""
INSERT_ROUTE = """
INSERT INTO routes (id, route_date, depot_id, driver_id, vehicle_id, status)
VALUES (%(route_id)s, %(route_date)s, %(depot_id)s, %(driver_id)s, %(vehicle_id)s, 'PLANNED')
"""
# ACTIVE lockers of the depot with shipments waiting for collection, nearest to the depot
# first; {distance} and {arrival} per dialect
INSERT_STOPS = """
INSERT INTO route_stops (id, route_id, locker_id, stop_order, planned_arrival)
SELECT %(first_stop_id)s + n - 1, %(route_id)s, locker_id, n, {arrival}
FROM (
    SELECT l.id AS locker_id, ROW_NUMBER() OVER (ORDER BY {distance}, l.id) AS n
    FROM lockers l JOIN facilities f ON f.id = l.depot_id
    WHERE l.depot_id = %(depot_id)s AND l.status = 'ACTIVE'
      AND EXISTS (SELECT 1 FROM shipments s
                  WHERE s.source_locker_id = l.id AND s.status = 'DROPPED_OFF')
) ranked
WHERE n <= %(max_stops)s
"""
INSERT_STOPS_POSTGRES = INSERT_STOPS.format(
    distance="ST_Distance(l.location, f.location, false)",
    arrival=f"%(start_time)s + n * interval '{STOP_MINUTES} minutes'",
)
INSERT_STOPS_MARIADB = INSERT_STOPS.format(
    distance=f"ST_Distance_Sphere(l.location, f.location, {EARTH_RADIUS_M})",
    arrival=f"%(start_time)s + INTERVAL ({STOP_MINUTES} * n) MINUTE",
)

CREATE = f"""
MATCH (depot:Facility {{id: $depot_id}})
CALL (depot) {{
    MATCH (d:Driver)-[:BASED_AT]->(depot)
    WHERE d.status = 'ACTIVE'
      AND NOT EXISTS {{ (:Route {{routeDate: $route_date}})-[:DRIVEN_BY]->(d) }}
    RETURN d ORDER BY d.id LIMIT 1
}}
CALL (depot) {{
    MATCH (v:Vehicle)-[:BASED_AT]->(depot)
    WHERE v.status = 'ACTIVE' AND NOT EXISTS {{ (:Route {{routeDate: $route_date}})-[:USES]->(v) }}
    RETURN v ORDER BY v.id LIMIT 1
}}
CREATE (r:Route {{id: $route_id, routeDate: $route_date, status: 'PLANNED'}}),
       (r)-[:PLANNED_AT]->(depot),
       (r)-[:DRIVEN_BY]->(d), (r)-[:USES]->(v)
WITH r, depot
CALL (r, depot) {{
    MATCH (l:Locker)-[:SERVED_BY]->(depot)
    WHERE l.status = 'ACTIVE' AND EXISTS {{ (:Shipment {{status: 'DROPPED_OFF'}})-[:FROM]->(l) }}
    WITH l ORDER BY {cypher_distance("l.location", "depot.location")}, l.id LIMIT $max_stops
    WITH collect(l) AS lockers
    UNWIND range(1, size(lockers)) AS n
    WITH lockers[n - 1] AS l, n
    CREATE (r)-[:STOP {{stopOrder: n,
        plannedArrival: $start_time + duration({{minutes: {STOP_MINUTES} * n}})}}]->(l)
    RETURN count(*) AS stops
}}
RETURN 1 + stops AS n
"""

CHECK_ROUTE_SQL = """
SELECT id, route_date, depot_id, driver_id, vehicle_id, status FROM routes WHERE id = %(route_id)s
"""
CHECK_STOPS_SQL = """
SELECT locker_id, stop_order, planned_arrival FROM route_stops
WHERE route_id = %(route_id)s ORDER BY stop_order
"""
CHECK_ROUTE_NEO4J = """
MATCH (r:Route {id: $route_id})
OPTIONAL MATCH (r)-[:PLANNED_AT]->(f:Facility)
OPTIONAL MATCH (r)-[:DRIVEN_BY]->(d:Driver)
OPTIONAL MATCH (r)-[:USES]->(v:Vehicle)
RETURN r.id AS id, r.routeDate AS route_date, f.id AS depot_id, d.id AS driver_id,
       v.id AS vehicle_id, r.status AS status
"""
CHECK_STOPS_NEO4J = """
MATCH (:Route {id: $route_id})-[s:STOP]->(l:Locker)
RETURN l.id AS locker_id, s.stopOrder AS stop_order, s.plannedArrival AS planned_arrival
ORDER BY stop_order
"""


@register
class C5CreateRoute(Scenario):
    """test-scenarios.md C5: a PLANNED route for a depot and day – a free driver and vehicle,
    and up to 30 stops at the depot's lockers with shipments waiting for collection, nearest
    first, 10 minutes apart. Returns 1 + the stops in every engine."""

    id = "C5"
    op = Op.CREATE
    level = Level.ADVANCED
    title = "Create a daily courier route"

    def setup(self, p: dict) -> dict:
        return {
            **p,
            "route_date": date.fromisoformat(p["route_date"]),
            "start_time": datetime.fromisoformat(p["start_time"]),
        }

    def postgres(self, db, p: dict) -> int:
        return self._sql(db, p, INSERT_STOPS_POSTGRES)

    def mariadb(self, db, p: dict) -> int:
        return self._sql(db, p, INSERT_STOPS_MARIADB)

    def _sql(self, db, p: dict, insert_stops: str) -> int:
        cur = db.cursor()
        driver = sql_run(cur, FREE_DRIVER, p).fetchone()
        vehicle = sql_run(cur, FREE_VEHICLE, p).fetchone()
        q = {**p, "driver_id": driver and driver[0], "vehicle_id": vehicle and vehicle[0]}
        count = sql_run(cur, INSERT_ROUTE, q).rowcount + sql_run(cur, insert_stops, q).rowcount
        cur.close()
        db.commit()
        return count

    def mongo(self, db, p: dict) -> int:
        day = datetime.combine(p["route_date"], datetime.min.time(), UTC)  # dates: UTC midnight
        depot = p["depot_id"]

        def free(collection: str, field: str):
            busy = db["routes"].distinct(field, {"routeDate": day})
            doc = db[collection].find_one(
                {"depotId": depot, "status": "ACTIVE", "_id": {"$nin": busy}},
                {"_id": 1},
                sort=[("_id", 1)],
            )
            return doc and doc["_id"]

        lon, lat = db["facilities"].find_one({"_id": depot}, {"location": 1})["location"][
            "coordinates"
        ]
        active = [
            d["_id"] for d in db["lockers"].find({"depotId": depot, "status": "ACTIVE"}, {"_id": 1})
        ]
        waiting = db["shipments"].distinct(
            "sourceLockerId", {"sourceLockerId": {"$in": active}, "status": "DROPPED_OFF"}
        )
        nearest = db["lockers"].aggregate(
            [
                {"$match": {"_id": {"$in": waiting}}},
                {"$project": {"distance": mongo_distance("$location.coordinates", lon, lat)}},
                {"$sort": {"distance": 1, "_id": 1}},
                {"$limit": p["max_stops"]},
            ]
        )
        stops = [
            {
                "lockerId": doc["_id"],
                "stopOrder": n,
                "plannedArrival": p["start_time"] + timedelta(minutes=STOP_MINUTES * n),
            }
            for n, doc in enumerate(nearest, start=1)
        ]
        route = {
            "_id": p["route_id"],
            "routeDate": day,
            "depotId": depot,
            "driverId": free("drivers", "driverId"),
            "vehicleId": free("vehicles", "vehicleId"),
            "status": "PLANNED",
            "stops": stops,
        }
        db["routes"].insert_one({k: v for k, v in route.items() if v is not None})
        return 1 + len(stops)

    def neo4j(self, db, p: dict) -> int:
        rows = db.run(CREATE, p)
        return rows[0]["n"] if rows else 0

    def check(self, engine: Engine, db, p: dict) -> object:
        match engine:
            case Engine.POSTGRES | Engine.MARIADB:
                route, stops = sql_rows(db, CHECK_ROUTE_SQL, p), sql_rows(db, CHECK_STOPS_SQL, p)
            case Engine.MONGO:
                doc = db["routes"].find_one({"_id": p["route_id"]})
                route = [
                    {
                        "id": doc["_id"],
                        "route_date": doc["routeDate"].date(),
                        "depot_id": doc["depotId"],
                        "driver_id": doc.get("driverId"),
                        "vehicle_id": doc.get("vehicleId"),
                        "status": doc["status"],
                    }
                ]
                stops = [
                    {
                        "locker_id": s["lockerId"],
                        "stop_order": s["stopOrder"],
                        "planned_arrival": s["plannedArrival"],
                    }
                    for s in doc["stops"]
                ]
            case Engine.NEO4J:
                route, stops = db.run(CHECK_ROUTE_NEO4J, p), db.run(CHECK_STOPS_NEO4J, p)
        return {"route": route, "stops": stops}
