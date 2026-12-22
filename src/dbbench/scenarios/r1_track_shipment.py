from dbbench.model import Level, Op
from dbbench.scenarios.base import Rows, Scenario, sql_rows
from dbbench.scenarios.registry import register

SELECT = """
SELECT s.tracking_number, s.status AS shipment_status, e.status, e.event_time,
       e.facility_id, e.locker_id
FROM shipments s
JOIN tracking_events e ON e.shipment_id = s.id
WHERE s.tracking_number = %(tracking_number)s
ORDER BY e.event_time, e.id
"""

MATCH = """
MATCH (s:Shipment {trackingNumber: $tracking_number})-[:HAS_EVENT]->(e:TrackingEvent)
OPTIONAL MATCH (e)-[:AT]->(x)
RETURN s.trackingNumber AS tracking_number, s.status AS shipment_status, e.status AS status,
       e.eventTime AS event_time,
       CASE WHEN x:Facility THEN x.id END AS facility_id,
       CASE WHEN x:Locker THEN x.id END AS locker_id
ORDER BY e.eventTime, e.id
"""


@register
class R1TrackShipment(Scenario):
    """test-scenarios.md R1: a shipment by its tracking number with its history, one row per
    tracking event in time order – a join, one document, or a traversal."""

    id = "R1"
    op = Op.READ
    level = Level.EASY
    title = "Track a shipment"

    def postgres(self, db, p: dict) -> Rows:
        return sql_rows(db, SELECT, p)

    mariadb = postgres

    def mongo(self, db, p: dict) -> Rows:
        s = db["shipments"].find_one(
            {"trackingNumber": p["tracking_number"]},
            {"trackingNumber": 1, "status": 1, "events": 1},
        )
        if s is None:
            return []
        return [  # events are stored in time order
            {
                "tracking_number": s["trackingNumber"],
                "shipment_status": s["status"],
                "status": e["status"],
                "event_time": e["eventTime"],
                "facility_id": e.get("facilityId"),
                "locker_id": e.get("lockerId"),
            }
            for e in s["events"]
        ]

    def neo4j(self, db, p: dict) -> Rows:
        return db.run(MATCH, p)
