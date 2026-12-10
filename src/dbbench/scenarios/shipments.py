"""A shipment with its tracking events in the same form in every engine: the check of the
scenarios that write shipments (C2, U1, U4)."""

import json

from dbbench.model import Engine
from dbbench.scenarios.base import snake_keys, sql_rows

# statuses before the shipment reaches its target locker: it can still be redirected
PENDING = ["CREATED", "DROPPED_OFF", "COLLECTED", "IN_HUB"]

SHIPMENT_SQL = """
SELECT id, tracking_number, sender_id, recipient_name, recipient_phone, recipient_email,
       source_locker_id, target_locker_id, size_class, tariff_id, price, status, route_id,
       created_at, updated_at
FROM shipments WHERE tracking_number = %(tracking_number)s
"""
EVENTS_SQL = """
SELECT e.status, e.event_time, e.facility_id, e.locker_id, e.details
FROM shipments s JOIN tracking_events e ON e.shipment_id = s.id
WHERE s.tracking_number = %(tracking_number)s
ORDER BY e.event_time, e.id
"""
# one row per combination of related nodes: a relationship too many shows up as an extra row
SHIPMENT_NEO4J = """
MATCH (s:Shipment {trackingNumber: $tracking_number})
OPTIONAL MATCH (c:Customer)-[:SENT]->(s)
OPTIONAL MATCH (s)-[:FROM]->(a:Locker)
OPTIONAL MATCH (s)-[:TO]->(b:Locker)
OPTIONAL MATCH (s)-[:PRICED_BY]->(t:Tariff)
OPTIONAL MATCH (s)-[:ON_ROUTE]->(r:Route)
RETURN properties(s) AS s, c.id AS sender_id, a.id AS source_locker_id,
       b.id AS target_locker_id, t.id AS tariff_id, r.id AS route_id
"""
EVENTS_NEO4J = """
MATCH (:Shipment {trackingNumber: $tracking_number})-[:HAS_EVENT]->(e:TrackingEvent)
OPTIONAL MATCH (e)-[:AT]->(x)
RETURN e.status AS status, e.eventTime AS event_time,
       CASE WHEN x:Facility THEN x.id END AS facility_id,
       CASE WHEN x:Locker THEN x.id END AS locker_id, e.details AS details
ORDER BY e.eventTime, e.id
"""


def shipment_state(engine: Engine, db, tracking_number: str) -> dict:
    """{"shipment": [row], "events": [rows in time order]}, with SQL column names; event
    details as parsed JSON (MongoDB events have no id, so ids are left out)."""
    p = {"tracking_number": tracking_number}
    match engine:
        case Engine.POSTGRES | Engine.MARIADB:
            shipment, events = sql_rows(db, SHIPMENT_SQL, p), sql_rows(db, EVENTS_SQL, p)
        case Engine.MONGO:
            doc = db["shipments"].find_one({"trackingNumber": tracking_number})
            shipment, events = [], []
            if doc is not None:
                events = [snake_keys(e) for e in doc.pop("events", [])]
                recipient = doc.pop("recipient", {})
                shipment = [
                    {
                        **snake_keys(doc),
                        **{f"recipient_{k}": v for k, v in recipient.items()},
                    }
                ]
        case Engine.NEO4J:
            shipment = [{**snake_keys(row.pop("s")), **row} for row in db.run(SHIPMENT_NEO4J, p)]
            events = db.run(EVENTS_NEO4J, p)
    for event in events:  # JSON text (MariaDB, Neo4j) → the same value as jsonb / a document
        if isinstance(event.get("details"), str):
            event["details"] = json.loads(event["details"])
    return {"shipment": shipment, "events": events}
