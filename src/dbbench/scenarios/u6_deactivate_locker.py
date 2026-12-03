import json

from dbbench.model import Engine, Level, Op
from dbbench.scenarios.base import Scenario, parse_times, sql_in, sql_rows, sql_run
from dbbench.scenarios.geo import (
    NEAREST_MARIADB,
    NEAREST_POSTGRES,
    cypher_distance,
    nearest_mongo,
    nearest_params,
)
from dbbench.scenarios.registry import register
from dbbench.scenarios.shipments import PENDING

REASON = "LOCKER_INACTIVE"
RADIUS_M = 10_000  # where a replacement locker is searched
SIZES = ("S", "M", "L")
EVENTS_PER_SIZE = 333  # event ids of a call: first_event_id + size index × 333 + n (block 1000)

LOCK_LOCKER = "SELECT longitude, latitude FROM lockers WHERE id = %(locker_id)s FOR UPDATE"
DEACTIVATE = "UPDATE lockers SET status = 'INACTIVE' WHERE id = %(locker_id)s"
# {pending}: sql_in placeholders
PENDING_SIZES = """
SELECT DISTINCT size_class FROM shipments
WHERE target_locker_id = %(locker_id)s AND status IN ({pending})
ORDER BY size_class
"""
# events first (they select the shipments still targeting the locker); {details} per dialect
INSERT_EVENTS = """
INSERT INTO tracking_events (id, shipment_id, status, event_time, details)
SELECT %(first_id)s + ROW_NUMBER() OVER (ORDER BY s.id) - 1, s.id, s.status, %(event_time)s,
       {details}
FROM shipments s
WHERE s.target_locker_id = %(locker_id)s AND s.size_class = %(size_class)s
  AND s.status IN ({pending})
"""
REDIRECT = """
UPDATE shipments SET target_locker_id = %(new_locker_id)s, updated_at = %(event_time)s
WHERE target_locker_id = %(locker_id)s AND size_class = %(size_class)s AND status IN ({pending})
"""
SQL = {
    Engine.POSTGRES: (NEAREST_POSTGRES, "CAST(%(details)s AS jsonb)"),
    Engine.MARIADB: (NEAREST_MARIADB, "%(details)s"),
}

# One query: deactivate, group the pending shipments by size, find the nearest locker per
# size (as geo.NEAREST_NEO4J, from the locker), rewire TO and add an event per shipment.
DEACTIVATE_NEO4J = f"""
MATCH (old:Locker {{id: $locker_id}})
SET old.status = 'INACTIVE'
WITH old
CALL (old) {{
    MATCH (s:Shipment)-[t:TO]->(old)
    WHERE s.status IN $pending
    WITH s, t ORDER BY s.id
    WITH s.sizeClass AS sc, collect({{s: s, t: t}}) AS items
    CALL (old, sc) {{
        MATCH (l:Locker)
        WHERE point.distance(l.location, old.location) <= $radius_m * 1.01
          AND l.status = 'ACTIVE' AND l.id <> old.id
          AND EXISTS {{ (l)-[:HAS_COMPARTMENT]->(:Compartment {{sizeClass: sc, status: 'FREE'}}) }}
        WITH l, {cypher_distance("l.location", "old.location")} AS distance_m
        WHERE distance_m <= $radius_m
        RETURN l AS target ORDER BY distance_m, l.id LIMIT 1
    }}
    UNWIND range(0, size(items) - 1) AS i
    WITH old, sc, target, items[i].s AS s, items[i].t AS t, i
    DELETE t
    CREATE (s)-[:TO]->(target)
    SET s.updatedAt = $event_time
    CREATE (s)-[:HAS_EVENT]->(:TrackingEvent {{
        id: $first_event_id + i
            + {EVENTS_PER_SIZE} * CASE sc WHEN 'S' THEN 0 WHEN 'M' THEN 1 ELSE 2 END,
        status: s.status, eventTime: $event_time,
        details: apoc.convert.toJson({{reason: $reason, previousTargetLockerId: old.id,
            newTargetLockerId: target.id}})}})
    RETURN count(*) AS shipments
}}
RETURN sum(1 + 2 * shipments) AS n
"""

# check: the locker, and the shipments redirected by this call with their new event
CHECK_LOCKER_SQL = """
SELECT l.status,
       (SELECT count(*) FROM shipments s
        WHERE s.target_locker_id = l.id AND s.status IN ({pending})) AS pending
FROM lockers l WHERE l.id = %(locker_id)s
"""
CHECK_REDIRECTED_SQL = """
SELECT s.tracking_number, s.target_locker_id, e.status, e.details
FROM shipments s JOIN tracking_events e ON e.shipment_id = s.id
WHERE e.id BETWEEN %(first_event_id)s AND %(first_event_id)s + 999
ORDER BY s.tracking_number
"""
CHECK_LOCKER_NEO4J = """
MATCH (l:Locker {id: $locker_id})
RETURN l.status AS status,
       COUNT { (s:Shipment)-[:TO]->(l) WHERE s.status IN $pending } AS pending
"""
CHECK_REDIRECTED_NEO4J = """
MATCH (s:Shipment)-[:HAS_EVENT]->(e:TrackingEvent)
WHERE e.id >= $first_event_id AND e.id <= $first_event_id + 999
MATCH (s)-[:TO]->(l:Locker)
RETURN s.trackingNumber AS tracking_number, l.id AS target_locker_id, e.status AS status,
       e.details AS details
ORDER BY tracking_number
"""


@register
class U6DeactivateLocker(Scenario):
    """test-scenarios.md U6: deactivate a locker and send its pending shipments (5–20), per
    size class, to the nearest ACTIVE locker with a FREE compartment of that size (as R3,
    within 10 km), each with an event whose details say why – in one transaction. Returns
    1 + 2 × redirected shipments in every engine."""

    id = "U6"
    op = Op.UPDATE
    level = Level.ADVANCED
    title = "Deactivate a locker and redirect shipments"
    warmup = 4  # the pool has 40 lockers: 4 + 3 runs × 12
    iterations = 12

    def setup(self, p: dict) -> dict:
        p = parse_times(p, "event_time")
        p["pending"] = PENDING
        p["pending_in"] = sql_in(p, "pending")
        p["reason"] = REASON
        p["radius_m"] = RADIUS_M
        return p

    def postgres(self, db, p: dict) -> int:
        return self._sql(db, p, Engine.POSTGRES)

    def mariadb(self, db, p: dict) -> int:
        return self._sql(db, p, Engine.MARIADB)

    def _sql(self, db, p: dict, engine: Engine) -> int:
        nearest, details_sql = SQL[engine]
        pending = p["pending_in"]
        cur = db.cursor()
        lon, lat = sql_run(cur, LOCK_LOCKER, p).fetchone()
        count = sql_run(cur, DEACTIVATE, p).rowcount
        sizes = [
            row[0] for row in sql_run(cur, PENDING_SIZES.format(pending=pending), p).fetchall()
        ]
        for size in sizes:
            q = nearest_params(lon, lat, size, RADIUS_M, 1, exclude_id=p["locker_id"])
            found = sql_run(cur, nearest, q).fetchone()
            if found is None:
                continue
            details = {"reason": REASON, "previousTargetLockerId": p["locker_id"],
                       "newTargetLockerId": found[0]}  # fmt: skip
            q = {
                **p,
                "size_class": size,
                "new_locker_id": found[0],
                "details": json.dumps(details),
                "first_id": p["first_event_id"] + EVENTS_PER_SIZE * SIZES.index(size),
            }
            insert = INSERT_EVENTS.format(details=details_sql, pending=pending)
            count += sql_run(cur, insert, q).rowcount
            count += sql_run(cur, REDIRECT.format(pending=pending), q).rowcount
        cur.close()
        db.commit()
        return count

    def mongo(self, db, p: dict) -> int:
        locker, t = p["locker_id"], p["event_time"]
        pending = {"targetLockerId": locker, "status": {"$in": PENDING}}
        with db.client.start_session() as session, session.start_transaction():
            old = db["lockers"].find_one_and_update(
                {"_id": locker}, {"$set": {"status": "INACTIVE"}}, {"location": 1}, session=session
            )
            lon, lat = old["location"]["coordinates"]
            count = 1
            for size in sorted(db["shipments"].distinct("sizeClass", pending, session=session)):
                q = nearest_params(lon, lat, size, RADIUS_M, 1, exclude_id=locker)
                found = list(db["lockers"].aggregate(nearest_mongo(q), session=session))
                if not found:
                    continue
                new = found[0]["locker_id"]
                event = {
                    "status": "$status",  # the shipment's current status
                    "eventTime": t,
                    "details": {
                        "reason": REASON,
                        "previousTargetLockerId": locker,
                        "newTargetLockerId": new,
                    },  # fmt: skip
                }
                result = db["shipments"].update_many(
                    {**pending, "sizeClass": size},
                    [
                        {
                            "$set": {
                                "targetLockerId": new,
                                "updatedAt": t,
                                "events": {"$concatArrays": ["$events", [event]]},
                            }
                        }
                    ],
                    session=session,
                )
                count += 2 * result.modified_count
        return count

    def neo4j(self, db, p: dict) -> int:
        return db.run(DEACTIVATE_NEO4J, p)[0]["n"]

    def check(self, engine: Engine, db, p: dict) -> object:
        match engine:
            case Engine.POSTGRES | Engine.MARIADB:
                locker = sql_rows(db, CHECK_LOCKER_SQL.format(pending=p["pending_in"]), p)
                redirected = sql_rows(db, CHECK_REDIRECTED_SQL, p)
            case Engine.MONGO:
                shipments = db["shipments"]
                locker = [
                    {
                        "status": db["lockers"].find_one({"_id": p["locker_id"]})["status"],
                        "pending": shipments.count_documents(
                            {"targetLockerId": p["locker_id"], "status": {"$in": PENDING}}
                        ),
                    }
                ]
                mine = {
                    "eventTime": p["event_time"],
                    "details.previousTargetLockerId": p["locker_id"],
                }
                redirected = list(
                    shipments.aggregate(
                        [
                            {"$match": {"events": {"$elemMatch": mine}}},
                            {"$unwind": "$events"},
                            {"$match": {f"events.{k}": v for k, v in mine.items()}},
                            {
                                "$project": {
                                    "_id": 0,
                                    "tracking_number": "$trackingNumber",
                                    "target_locker_id": "$targetLockerId",
                                    "status": "$events.status",
                                    "details": "$events.details",
                                }
                            },
                            {"$sort": {"tracking_number": 1}},
                        ]
                    )
                )
            case Engine.NEO4J:
                locker = db.run(CHECK_LOCKER_NEO4J, p)
                redirected = db.run(CHECK_REDIRECTED_NEO4J, p)
        for row in redirected:  # JSON text (MariaDB, Neo4j) → the same value as jsonb / a document
            if isinstance(row["details"], str):
                row["details"] = json.loads(row["details"])
        return {"locker": locker, "redirected": redirected}
