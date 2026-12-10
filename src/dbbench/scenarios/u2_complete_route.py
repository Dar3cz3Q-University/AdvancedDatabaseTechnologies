from dbbench.model import Engine, Level, Op
from dbbench.scenarios.base import Scenario, parse_times, sql_rows, sql_transaction
from dbbench.scenarios.registry import register

# events first (they select the shipments still OUT_FOR_DELIVERY), ids in shipment order
INSERT_EVENTS = """
INSERT INTO tracking_events (id, shipment_id, status, event_time, locker_id)
SELECT %(first_event_id)s + ROW_NUMBER() OVER (ORDER BY s.id) - 1, s.id, 'READY_FOR_PICKUP',
       %(event_time)s, s.target_locker_id
FROM shipments s
WHERE s.route_id = %(route_id)s AND s.status = 'OUT_FOR_DELIVERY'
"""
UPDATE_SHIPMENTS = """
UPDATE shipments SET status = 'READY_FOR_PICKUP', updated_at = %(event_time)s
WHERE route_id = %(route_id)s AND status = 'OUT_FOR_DELIVERY'
"""
COMPLETE_ROUTE = (
    "UPDATE routes SET status = 'COMPLETED' WHERE id = %(route_id)s AND status = 'IN_PROGRESS'"
)

COMPLETE = """
MATCH (r:Route {id: $route_id}) WHERE r.status = 'IN_PROGRESS'
SET r.status = 'COMPLETED'
WITH r
CALL (r) {
    MATCH (s:Shipment)-[:ON_ROUTE]->(r)
    WHERE s.status = 'OUT_FOR_DELIVERY'
    MATCH (s)-[:TO]->(l:Locker)
    WITH s, l ORDER BY s.id
    WITH collect({s: s, l: l}) AS rows
    UNWIND range(0, size(rows) - 1) AS i
    WITH rows[i].s AS s, rows[i].l AS l, i
    SET s.status = 'READY_FOR_PICKUP', s.updatedAt = $event_time
    CREATE (s)-[:HAS_EVENT]->(:TrackingEvent {id: $first_event_id + i, status: 'READY_FOR_PICKUP',
        eventTime: $event_time})-[:AT]->(l)
    RETURN count(*) AS shipments
}
RETURN sum(1 + 2 * shipments) AS n
"""

# check: the route, and its shipments by status / with the new event at their target locker
CHECK_SQL = """
SELECT r.status AS route_status,
       (SELECT count(*) FROM shipments s
        WHERE s.route_id = r.id AND s.status = 'READY_FOR_PICKUP'
          AND s.updated_at = %(event_time)s) AS ready,
       (SELECT count(*) FROM shipments s
        WHERE s.route_id = r.id AND s.status = 'OUT_FOR_DELIVERY') AS out_for_delivery,
       (SELECT count(*) FROM shipments s JOIN tracking_events e ON e.shipment_id = s.id
        WHERE s.route_id = r.id AND e.status = 'READY_FOR_PICKUP'
          AND e.event_time = %(event_time)s AND e.locker_id = s.target_locker_id) AS events
FROM routes r WHERE r.id = %(route_id)s
"""
CHECK_NEO4J = """
MATCH (r:Route {id: $route_id})
RETURN r.status AS route_status,
       COUNT { (s:Shipment)-[:ON_ROUTE]->(r)
               WHERE s.status = 'READY_FOR_PICKUP' AND s.updatedAt = $event_time } AS ready,
       COUNT { (s:Shipment)-[:ON_ROUTE]->(r) WHERE s.status = 'OUT_FOR_DELIVERY' }
           AS out_for_delivery,
       COUNT { MATCH (s:Shipment)-[:ON_ROUTE]->(r), (s)-[:TO]->(l:Locker),
                     (s)-[:HAS_EVENT]->(e:TrackingEvent)-[:AT]->(l)
               WHERE e.status = 'READY_FOR_PICKUP' AND e.eventTime = $event_time
               RETURN e } AS events
"""


@register
class U2CompleteRoute(Scenario):
    """test-scenarios.md U2: every OUT_FOR_DELIVERY shipment of an IN_PROGRESS route (100–300)
    becomes READY_FOR_PICKUP with an event at its target locker, and the route COMPLETED, in
    one transaction – set-based UPDATE + INSERT … SELECT, an update pipeline, or SET + CREATE
    per row. Returns 1 + 2 × shipments in every engine."""

    id = "U2"
    op = Op.UPDATE
    level = Level.ADVANCED
    title = "Bulk status update on a route"
    warmup = 1  # the pool has 16 routes: 1 + 3 runs × 5
    iterations = 5

    def setup(self, p: dict) -> dict:
        return parse_times(p, "event_time")

    def postgres(self, db, p: dict) -> int:
        return sql_transaction(db, [INSERT_EVENTS, UPDATE_SHIPMENTS, COMPLETE_ROUTE], p)

    mariadb = postgres

    def mongo(self, db, p: dict) -> int:
        event = {
            "status": "READY_FOR_PICKUP",
            "eventTime": p["event_time"],
            "lockerId": "$targetLockerId",
        }
        with db.client.start_session() as session, session.start_transaction():
            shipments = db["shipments"].update_many(
                {"routeId": p["route_id"], "status": "OUT_FOR_DELIVERY"},
                [
                    {
                        "$set": {
                            "status": "READY_FOR_PICKUP",
                            "updatedAt": p["event_time"],
                            "events": {"$concatArrays": ["$events", [event]]},
                        }
                    }
                ],
                session=session,
            )
            route = db["routes"].update_one(
                {"_id": p["route_id"], "status": "IN_PROGRESS"},
                {"$set": {"status": "COMPLETED"}},
                session=session,
            )
        return route.modified_count + 2 * shipments.modified_count

    def neo4j(self, db, p: dict) -> int:
        return db.run(COMPLETE, p)[0]["n"]

    def check(self, engine: Engine, db, p: dict) -> object:
        match engine:
            case Engine.POSTGRES | Engine.MARIADB:
                return sql_rows(db, CHECK_SQL, p)
            case Engine.MONGO:
                route, t = p["route_id"], p["event_time"]
                shipments = db["shipments"]
                events = shipments.aggregate(
                    [
                        {"$match": {"routeId": route}},
                        {"$unwind": "$events"},
                        {
                            "$match": {
                                "events.status": "READY_FOR_PICKUP",
                                "events.eventTime": t,
                                "$expr": {"$eq": ["$events.lockerId", "$targetLockerId"]},
                            }
                        },
                        {"$count": "n"},
                    ]
                )
                return [
                    {
                        "route_status": db["routes"].find_one({"_id": route})["status"],
                        "ready": shipments.count_documents(
                            {"routeId": route, "status": "READY_FOR_PICKUP", "updatedAt": t}
                        ),
                        "out_for_delivery": shipments.count_documents(
                            {"routeId": route, "status": "OUT_FOR_DELIVERY"}
                        ),
                        "events": next(events, {"n": 0})["n"],
                    }
                ]
            case Engine.NEO4J:
                return db.run(CHECK_NEO4J, p)
