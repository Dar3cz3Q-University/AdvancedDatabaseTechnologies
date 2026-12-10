from dbbench.model import Engine, Level, Op
from dbbench.scenarios.base import Scenario, parse_times, sql_run
from dbbench.scenarios.registry import register
from dbbench.scenarios.shipments import shipment_state

# the shipment, locked, only while its status allows the transition
LOCK = """
SELECT id FROM shipments
WHERE tracking_number = %(tracking_number)s AND status = %(expected_status)s
FOR UPDATE
"""
UPDATE = """
UPDATE shipments SET status = %(new_status)s, updated_at = %(event_time)s
WHERE id = %(shipment_id)s
"""
INSERT_EVENT = """
INSERT INTO tracking_events (id, shipment_id, status, event_time, facility_id)
VALUES (%(event_id)s, %(shipment_id)s, %(new_status)s, %(event_time)s, %(facility_id)s)
"""

CHANGE = """
MATCH (s:Shipment {trackingNumber: $tracking_number}) WHERE s.status = $expected_status
MATCH (f:Facility {id: $facility_id})
SET s.status = $new_status, s.updatedAt = $event_time
CREATE (s)-[:HAS_EVENT]->(:TrackingEvent {id: $event_id, status: $new_status,
    eventTime: $event_time})-[:AT]->(f)
RETURN 2 * count(s) AS n
"""


@register
class U1ChangeShipmentStatus(Scenario):
    """test-scenarios.md U1: the next status (COLLECTED → IN_HUB at the hub) – a transaction
    over a row update and an event insert, one atomic update with $push, or SET + a new node.
    Returns 2 (shipment + event, as the SQL rows) in every engine; 0 when the status no
    longer allows the change."""

    id = "U1"
    op = Op.UPDATE
    level = Level.MEDIUM
    title = "Change the status of a shipment"

    def setup(self, p: dict) -> dict:
        return parse_times(p, "event_time")

    def postgres(self, db, p: dict) -> int:
        cur = db.cursor()
        row = sql_run(cur, LOCK, p).fetchone()
        if row is None:
            cur.close()
            db.rollback()
            return 0
        q = {**p, "shipment_id": row[0]}
        count = sql_run(cur, UPDATE, q).rowcount + sql_run(cur, INSERT_EVENT, q).rowcount
        cur.close()
        db.commit()
        return count

    mariadb = postgres

    def mongo(self, db, p: dict) -> int:
        event = {
            "status": p["new_status"],
            "eventTime": p["event_time"],
            "facilityId": p["facility_id"],
        }
        result = db["shipments"].update_one(
            {"trackingNumber": p["tracking_number"], "status": p["expected_status"]},
            {
                "$set": {"status": p["new_status"], "updatedAt": p["event_time"]},
                "$push": {"events": event},
            },
        )
        return 2 * result.modified_count

    def neo4j(self, db, p: dict) -> int:
        return db.run(CHANGE, p)[0]["n"]

    def check(self, engine: Engine, db, p: dict) -> object:
        return shipment_state(engine, db, p["tracking_number"])
