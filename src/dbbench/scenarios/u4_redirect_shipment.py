import json

from dbbench.model import Engine, Level, Op
from dbbench.scenarios.base import Scenario, parse_times, sql_in, sql_run
from dbbench.scenarios.registry import register
from dbbench.scenarios.shipments import PENDING, shipment_state

REASON = "RECIPIENT_REQUEST"

# the shipment, locked, only while it can still be redirected ({pending}: sql_in)
LOCK = """
SELECT id, status, size_class, target_locker_id FROM shipments
WHERE tracking_number = %(tracking_number)s AND status IN ({pending})
FOR UPDATE
"""
# the new locker is ACTIVE and has a FREE compartment of the shipment's size
FREE_COMPARTMENT = """
SELECT c.id FROM lockers l JOIN compartments c ON c.locker_id = l.id
WHERE l.id = %(new_target_locker_id)s AND l.status = 'ACTIVE'
  AND c.size_class = %(size_class)s AND c.status = 'FREE'
LIMIT 1
"""
UPDATE = """
UPDATE shipments SET target_locker_id = %(new_target_locker_id)s, updated_at = %(event_time)s
WHERE id = %(shipment_id)s
"""
# {details}: the JSON text as jsonb (PostgreSQL) or as is (MariaDB JSON)
INSERT_EVENT = """
INSERT INTO tracking_events (id, shipment_id, status, event_time, details)
VALUES (%(event_id)s, %(shipment_id)s, %(status)s, %(event_time)s, {details})
"""
INSERT_EVENT_POSTGRES = INSERT_EVENT.format(details="CAST(%(details)s AS jsonb)")
INSERT_EVENT_MARIADB = INSERT_EVENT.format(details="%(details)s")

# details: a JSON string, as in the loaded events
REDIRECT = """
MATCH (s:Shipment {trackingNumber: $tracking_number})-[old:TO]->(previous:Locker)
WHERE s.status IN $pending
MATCH (l:Locker {id: $new_target_locker_id})
WHERE l.status = 'ACTIVE'
  AND EXISTS { (l)-[:HAS_COMPARTMENT]->(:Compartment {sizeClass: s.sizeClass, status: 'FREE'}) }
DELETE old
CREATE (s)-[:TO]->(l)
SET s.updatedAt = $event_time
CREATE (s)-[:HAS_EVENT]->(:TrackingEvent {id: $event_id, status: s.status,
    eventTime: $event_time, details: apoc.convert.toJson({reason: $reason,
        previousTargetLockerId: previous.id, newTargetLockerId: l.id})})
RETURN 2 * count(s) AS n
"""


@register
class U4RedirectShipment(Scenario):
    """test-scenarios.md U4: a pending shipment to another locker, after checking that the
    locker is ACTIVE with a FREE compartment of the shipment's size; the event keeps the
    redirect as semi-structured details (jsonb / JSON / document / JSON string). Returns 2
    (shipment + event, as the SQL rows) in every engine; 0 when the check fails."""

    id = "U4"
    op = Op.UPDATE
    level = Level.MEDIUM
    title = "Redirect a shipment to another locker"

    def setup(self, p: dict) -> dict:
        p = parse_times(p, "event_time")
        p["pending"] = PENDING
        p["lock"] = LOCK.format(pending=sql_in(p, "pending"))
        p["reason"] = REASON
        return p

    def postgres(self, db, p: dict) -> int:
        return self._sql(db, p, INSERT_EVENT_POSTGRES)

    def mariadb(self, db, p: dict) -> int:
        return self._sql(db, p, INSERT_EVENT_MARIADB)

    def _sql(self, db, p: dict, insert_event: str) -> int:
        cur = db.cursor()
        shipment = sql_run(cur, p["lock"], p).fetchone()
        free = None
        if shipment is not None:
            shipment_id, status, size_class, previous = shipment
            free = sql_run(cur, FREE_COMPARTMENT, {**p, "size_class": size_class}).fetchone()
        if free is None:
            cur.close()
            db.rollback()
            return 0
        details = {
            "reason": REASON,
            "previousTargetLockerId": previous,
            "newTargetLockerId": p["new_target_locker_id"],
        }
        q = {**p, "shipment_id": shipment_id, "status": status, "details": json.dumps(details)}
        count = sql_run(cur, UPDATE, q).rowcount + sql_run(cur, insert_event, q).rowcount
        cur.close()
        db.commit()
        return count

    def mongo(self, db, p: dict) -> int:
        shipments = db["shipments"]
        s = shipments.find_one(
            {"trackingNumber": p["tracking_number"], "status": {"$in": PENDING}},
            {"status": 1, "sizeClass": 1, "targetLockerId": 1},
        )
        if s is None:
            return 0
        free = db["lockers"].find_one(
            {
                "_id": p["new_target_locker_id"],
                "status": "ACTIVE",
                "compartments": {"$elemMatch": {"sizeClass": s["sizeClass"], "status": "FREE"}},
            },
            {"_id": 1},
        )
        if free is None:
            return 0
        event = {
            "status": s["status"],
            "eventTime": p["event_time"],
            "details": {
                "reason": REASON,
                "previousTargetLockerId": s["targetLockerId"],
                "newTargetLockerId": p["new_target_locker_id"],
            },
        }
        # applied only if nobody changed status or target since the read
        result = shipments.update_one(
            {"_id": s["_id"], "status": s["status"], "targetLockerId": s["targetLockerId"]},
            {
                "$set": {"targetLockerId": p["new_target_locker_id"], "updatedAt": p["event_time"]},
                "$push": {"events": event},
            },
        )
        return 2 * result.modified_count

    def neo4j(self, db, p: dict) -> int:
        return db.run(REDIRECT, p)[0]["n"]

    def check(self, engine: Engine, db, p: dict) -> object:
        return shipment_state(engine, db, p["tracking_number"])
