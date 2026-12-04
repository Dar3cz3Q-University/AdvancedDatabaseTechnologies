from datetime import UTC, date, datetime

from dbbench.model import Level, Op
from dbbench.scenarios.base import Rows, Scenario, sql_rows
from dbbench.scenarios.registry import register

# Shipments picked up in the month (status PICKED_UP, updated_at = the PICKED_UP time) from
# the lockers of the depot; delivery time = PICKED_UP − DROPPED_OFF event time.
# {seconds}: the time difference in seconds as a double in each SQL dialect.
SELECT = """
SELECT s.size_class, count(*) AS shipments, avg({seconds}) AS avg_delivery_s
FROM lockers l
JOIN shipments s ON s.target_locker_id = l.id
JOIN tracking_events p ON p.shipment_id = s.id AND p.status = 'PICKED_UP'
JOIN tracking_events d ON d.shipment_id = s.id AND d.status = 'DROPPED_OFF'
WHERE l.depot_id = %(depot_id)s AND s.status = 'PICKED_UP'
  AND s.updated_at >= %(month_start)s AND s.updated_at < %(month_end)s
GROUP BY s.size_class
ORDER BY s.size_class
"""
SELECT_POSTGRES = SELECT.format(
    seconds="CAST(EXTRACT(EPOCH FROM p.event_time - d.event_time) AS double precision)"
)
SELECT_MARIADB = SELECT.format(
    seconds="CAST(TIMESTAMPDIFF(SECOND, d.event_time, p.event_time) AS DOUBLE)"
)

MATCH = """
MATCH (:Facility {id: $depot_id})<-[:SERVED_BY]-(:Locker)<-[:TO]-(s:Shipment)
WHERE s.status = 'PICKED_UP' AND s.updatedAt >= $month_start AND s.updatedAt < $month_end
MATCH (s)-[:HAS_EVENT]->(p:TrackingEvent {status: 'PICKED_UP'})
MATCH (s)-[:HAS_EVENT]->(d:TrackingEvent {status: 'DROPPED_OFF'})
RETURN s.sizeClass AS size_class, count(*) AS shipments,
       avg(duration.inSeconds(d.eventTime, p.eventTime).seconds) AS avg_delivery_s
ORDER BY size_class
"""


def _event(status: str) -> dict:
    """The embedded event with the status (the first one)."""
    return {"$first": {"$filter": {"input": "$events", "cond": {"$eq": ["$$this.status", status]}}}}


@register
class R6DepotMonthlyReport(Scenario):
    """test-scenarios.md R6: per size class, the shipments picked up in a month from the
    depot's lockers and their average delivery time – joins over 4 tables, an aggregation
    over embedded events, or a traversal from the depot."""

    id = "R6"
    op = Op.READ
    level = Level.MEDIUM
    title = "Depot monthly delivery report"

    def setup(self, p: dict) -> dict:
        def midnight(day: str) -> datetime:
            return datetime.combine(date.fromisoformat(day), datetime.min.time(), UTC)

        return {
            **p,
            "month_start": midnight(p["month_start"]),
            "month_end": midnight(p["month_end"]),
        }

    def postgres(self, db, p: dict) -> Rows:
        return sql_rows(db, SELECT_POSTGRES, p)

    def mariadb(self, db, p: dict) -> Rows:
        return sql_rows(db, SELECT_MARIADB, p)

    def mongo(self, db, p: dict) -> Rows:
        lockers = [doc["_id"] for doc in db["lockers"].find({"depotId": p["depot_id"]}, {"_id": 1})]
        pipeline = [
            {
                "$match": {
                    "targetLockerId": {"$in": lockers},
                    "status": "PICKED_UP",
                    "updatedAt": {"$gte": p["month_start"], "$lt": p["month_end"]},
                }
            },
            {"$project": {"sizeClass": 1, "p": _event("PICKED_UP"), "d": _event("DROPPED_OFF")}},
            {
                "$group": {
                    "_id": "$sizeClass",
                    "shipments": {"$sum": 1},
                    "avg_delivery_s": {
                        "$avg": {"$divide": [{"$subtract": ["$p.eventTime", "$d.eventTime"]}, 1000]}
                    },
                }
            },
            {"$sort": {"_id": 1}},
            {"$project": {"_id": 0, "size_class": "$_id", "shipments": 1, "avg_delivery_s": 1}},
        ]
        return list(db["shipments"].aggregate(pipeline))

    def neo4j(self, db, p: dict) -> Rows:
        return db.run(MATCH, p)

    def normalize(self, result: object) -> object:
        """Engines average in a different way, so the last bits differ, and rounding an
        average that ends in exactly …5 (e.g. 1/16) then goes either way. Event times are
        whole seconds: recover the exact total and divide it the same way for every engine."""
        return [
            {
                **row,
                "avg_delivery_s": round(row["avg_delivery_s"] * row["shipments"])
                / row["shipments"],
            }
            for row in result
        ]
