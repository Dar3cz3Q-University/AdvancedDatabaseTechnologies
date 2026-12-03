from datetime import UTC, datetime

from dbbench.model import Engine, Level, Op
from dbbench.scenarios.base import Scenario, parse_times, sql_run
from dbbench.scenarios.registry import register
from dbbench.scenarios.shipments import shipment_state

# the tariff valid on the day the shipment is registered
TARIFF = """
SELECT id, price FROM tariffs
WHERE size_class = %(size_class)s AND valid_from <= %(day)s
  AND (valid_to IS NULL OR valid_to >= %(day)s)
"""
INSERT_SHIPMENT = """
INSERT INTO shipments
    (id, tracking_number, sender_id, recipient_name, recipient_phone, recipient_email,
     source_locker_id, target_locker_id, size_class, tariff_id, price, status, created_at,
     updated_at)
VALUES (%(shipment_id)s, %(tracking_number)s, %(sender_id)s, %(recipient_name)s,
        %(recipient_phone)s, %(recipient_email)s, %(source_locker_id)s, %(target_locker_id)s,
        %(size_class)s, %(tariff_id)s, %(price)s, 'CREATED', %(created_at)s, %(created_at)s)
"""
INSERT_EVENT = """
INSERT INTO tracking_events (id, shipment_id, status, event_time)
VALUES (%(event_id)s, %(shipment_id)s, 'CREATED', %(created_at)s)
"""

CREATE = """
MATCH (c:Customer {id: $sender_id})
MATCH (a:Locker {id: $source_locker_id})
MATCH (b:Locker {id: $target_locker_id})
MATCH (t:Tariff {sizeClass: $size_class})
WHERE t.validFrom <= $day AND (t.validTo IS NULL OR t.validTo >= $day)
CREATE (s:Shipment {id: $shipment_id, trackingNumber: $tracking_number,
    recipientName: $recipient_name, recipientPhone: $recipient_phone,
    recipientEmail: $recipient_email, sizeClass: $size_class, price: t.price,
    status: 'CREATED', createdAt: $created_at, updatedAt: $created_at})
CREATE (c)-[:SENT]->(s), (s)-[:FROM]->(a), (s)-[:TO]->(b), (s)-[:PRICED_BY]->(t),
    (s)-[:HAS_EVENT]->(:TrackingEvent {id: $event_id, status: 'CREATED',
        eventTime: $created_at})
RETURN 2 * count(s) AS n
"""


@register
class C2RegisterShipment(Scenario):
    """test-scenarios.md C2: read the tariff valid today, then write the shipment with its
    price and its CREATED event in one transaction – 2 rows, 1 document, or 2 nodes and
    5 relationships. Returns 2 (shipment + event, as the SQL rows) in every engine."""

    id = "C2"
    op = Op.CREATE
    level = Level.MEDIUM
    title = "Register a shipment with its first event"

    def setup(self, p: dict) -> dict:
        p = parse_times(p, "created_at")
        p["day"] = p["created_at"].date()
        return p

    def postgres(self, db, p: dict) -> int:
        cur = db.cursor()
        tariff_id, price = sql_run(cur, TARIFF, p).fetchone()
        q = {**p, "tariff_id": tariff_id, "price": price}
        count = sql_run(cur, INSERT_SHIPMENT, q).rowcount + sql_run(cur, INSERT_EVENT, q).rowcount
        cur.close()
        db.commit()
        return count

    mariadb = postgres

    def mongo(self, db, p: dict) -> int:
        day = datetime.combine(p["day"], datetime.min.time(), UTC)  # dates: UTC midnight
        tariff = db["tariffs"].find_one(
            {
                "sizeClass": p["size_class"],
                "validFrom": {"$lte": day},
                "$or": [{"validTo": None}, {"validTo": {"$gte": day}}],
            },
            {"price": 1},
        )
        recipient = {
            "name": p["recipient_name"],
            "phone": p["recipient_phone"],
            "email": p["recipient_email"],
        }
        db["shipments"].insert_one(
            {
                "_id": p["shipment_id"],
                "trackingNumber": p["tracking_number"],
                "senderId": p["sender_id"],
                "sourceLockerId": p["source_locker_id"],
                "targetLockerId": p["target_locker_id"],
                "sizeClass": p["size_class"],
                "tariffId": tariff["_id"],
                "price": tariff["price"],
                "status": "CREATED",
                "createdAt": p["created_at"],
                "updatedAt": p["created_at"],
                "events": [{"status": "CREATED", "eventTime": p["created_at"]}],
                "recipient": {k: v for k, v in recipient.items() if v is not None},
            }
        )
        return 2

    def neo4j(self, db, p: dict) -> int:
        return db.run(CREATE, p)[0]["n"]

    def check(self, engine: Engine, db, p: dict) -> object:
        return shipment_state(engine, db, p["tracking_number"])
