from dbbench.model import Level, Op
from dbbench.scenarios.base import Rows, Scenario, parse_times, sql_in, sql_rows
from dbbench.scenarios.registry import register

# {statuses}: one placeholder per status (sql_in)
SELECT = """
SELECT s.tracking_number, s.status, s.created_at, s.size_class, s.price,
       a.city AS source_city, b.city AS target_city
FROM shipments s
JOIN lockers a ON a.id = s.source_locker_id
JOIN lockers b ON b.id = s.target_locker_id
WHERE s.sender_id = %(customer_id)s
  AND s.created_at >= %(date_from)s AND s.created_at < %(date_to)s
  AND s.status IN ({statuses})
ORDER BY s.created_at DESC, s.id DESC
LIMIT %(limit)s
"""

MATCH = """
MATCH (:Customer {id: $customer_id})-[:SENT]->(s:Shipment)
WHERE s.createdAt >= $date_from AND s.createdAt < $date_to AND s.status IN $statuses
WITH s ORDER BY s.createdAt DESC, s.id DESC LIMIT $limit
MATCH (s)-[:FROM]->(a:Locker), (s)-[:TO]->(b:Locker)
RETURN s.trackingNumber AS tracking_number, s.status AS status, s.createdAt AS created_at,
       s.sizeClass AS size_class, s.price AS price, a.city AS source_city,
       b.city AS target_city
ORDER BY s.createdAt DESC, s.id DESC
"""


def _city(field: str, alias: str) -> dict:
    return {
        "$lookup": {
            "from": "lockers",
            "localField": field,
            "foreignField": "_id",
            "pipeline": [{"$project": {"city": 1}}],
            "as": alias,
        }
    }


@register
class R2CustomerShipments(Scenario):
    """test-scenarios.md R2: one page (50) of a business customer's shipments in 90 days with
    a status filter, newest first, with the source / target locker city – joins, $lookup, or
    a traversal from the customer."""

    id = "R2"
    op = Op.READ
    level = Level.MEDIUM
    title = "Customer's shipments: filter, sort, page"

    def setup(self, p: dict) -> dict:
        p = parse_times(p, "date_from", "date_to")
        p["status_in"] = sql_in(p, "statuses")
        return p

    def postgres(self, db, p: dict) -> Rows:
        return sql_rows(db, SELECT.format(statuses=p["status_in"]), p)

    mariadb = postgres

    def mongo(self, db, p: dict) -> Rows:
        pipeline = [
            {
                "$match": {
                    "senderId": p["customer_id"],
                    "createdAt": {"$gte": p["date_from"], "$lt": p["date_to"]},
                    "status": {"$in": p["statuses"]},
                }
            },
            {"$sort": {"createdAt": -1, "_id": -1}},
            {"$limit": p["limit"]},
            _city("sourceLockerId", "source"),
            _city("targetLockerId", "target"),
            {
                "$project": {
                    "_id": 0,
                    "tracking_number": "$trackingNumber",
                    "status": 1,
                    "created_at": "$createdAt",
                    "size_class": "$sizeClass",
                    "price": 1,
                    "source_city": {"$first": "$source.city"},
                    "target_city": {"$first": "$target.city"},
                }
            },
        ]
        return list(db["shipments"].aggregate(pipeline))

    def neo4j(self, db, p: dict) -> Rows:
        return db.run(MATCH, p)
