from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from bson.decimal128 import Decimal128

from dbbench.model import Engine, Level, Op
from dbbench.scenarios.base import Scenario, sql_rows, sql_transaction
from dbbench.scenarios.registry import register

CLOSE = """
UPDATE tariffs SET valid_to = %(valid_to)s
WHERE size_class = %(size_class)s AND valid_to IS NULL
"""
INSERT = """
INSERT INTO tariffs (id, size_class, price, valid_from, valid_to)
VALUES (%(tariff_id)s, %(size_class)s, %(price)s, %(valid_from)s, NULL)
"""

# one query = one auto-commit transaction
CHANGE = """
MATCH (t:Tariff {sizeClass: $size_class}) WHERE t.validTo IS NULL
SET t.validTo = $valid_to
CREATE (n:Tariff {id: $tariff_id, sizeClass: $size_class, price: $price,
    validFrom: $valid_from})
RETURN count(t) + count(n) AS n
"""

# check: the closed tariff and the new one
CHECK_SQL = """
SELECT id, size_class, price, valid_from, valid_to FROM tariffs
WHERE size_class = %(size_class)s ORDER BY valid_from DESC LIMIT 2
"""
CHECK_NEO4J = """
MATCH (t:Tariff {sizeClass: $size_class})
RETURN t.id AS id, t.sizeClass AS size_class, t.price AS price, t.validFrom AS valid_from,
       t.validTo AS valid_to
ORDER BY t.validFrom DESC LIMIT 2
"""


def _midnight(d: date) -> datetime:
    """MongoDB has no date-only type: dates are stored as UTC midnight (as in the loader)."""
    return datetime.combine(d, datetime.min.time(), UTC)


@register
class U5ChangeTariffPrice(Scenario):
    """test-scenarios.md U5: close the current tariff of a size class (valid_to = day before)
    and insert the new one, in one transaction. Each call closes the tariff the previous call
    of the same size class opened."""

    id = "U5"
    op = Op.UPDATE
    level = Level.EASY
    title = "Change a tariff price"

    def setup(self, p: dict) -> dict:
        valid_from = date.fromisoformat(p["valid_from"])
        return {**p, "valid_from": valid_from, "valid_to": valid_from - timedelta(days=1)}

    def postgres(self, db, p: dict) -> int:
        return sql_transaction(db, [CLOSE, INSERT], p)

    mariadb = postgres

    def mongo(self, db, p: dict) -> int:
        tariffs = db["tariffs"]
        with db.client.start_session() as session, session.start_transaction():
            closed = tariffs.update_one(
                {"sizeClass": p["size_class"], "validTo": None},  # None: the field is absent
                {"$set": {"validTo": _midnight(p["valid_to"])}},
                session=session,
            )
            tariffs.insert_one(
                {
                    "_id": p["tariff_id"],
                    "sizeClass": p["size_class"],
                    "price": Decimal128(Decimal(f"{p['price']:.2f}")),  # money: Decimal128
                    "validFrom": _midnight(p["valid_from"]),
                },
                session=session,
            )
        return closed.modified_count + 1

    def neo4j(self, db, p: dict) -> int:
        return db.run(CHANGE, p)[0]["n"]

    def check(self, engine: Engine, db, p: dict) -> object:
        match engine:
            case Engine.POSTGRES | Engine.MARIADB:
                return sql_rows(db, CHECK_SQL, p)
            case Engine.MONGO:
                cursor = db["tariffs"].find(
                    {"sizeClass": p["size_class"]}, sort=[("validFrom", -1)], limit=2
                )
                return [
                    {
                        "id": t["_id"],
                        "size_class": t["sizeClass"],
                        "price": t["price"],
                        "valid_from": t["validFrom"].date(),
                        "valid_to": t["validTo"].date() if "validTo" in t else None,
                    }
                    for t in cursor
                ]
            case Engine.NEO4J:
                return db.run(CHECK_NEO4J, p)
