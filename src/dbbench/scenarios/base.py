"""Base class of a scenario (architecture.md §3.2) and helpers for the engine methods.

A scenario implements one method per engine: postgres, mariadb, mongo, neo4j. A method gets
the adapter's handle and the prepared parameters, does only the measured work (fully reads
the result, commits) and returns the rows (list of dicts) or, for writes, the number of rows
or documents changed. Keys of returned dicts are snake_case in every engine, so results can be
compared (see results.canonical).
"""

import re
from datetime import datetime
from functools import cache
from typing import ClassVar

from dbbench.model import Engine, Level, Op

Rows = list[dict]


class Scenario:
    id: ClassVar[str]
    op: ClassVar[Op]
    level: ClassVar[Level]
    title: ClassVar[str]
    warmup: ClassVar[int] = 10
    """Calls before the measured runs (not recorded)."""
    iterations: ClassVar[int] = 30
    """Calls per run, each with its own parameter set."""

    def setup(self, p: dict) -> dict:
        """Turn a parameter set from the pool into call arguments (not timed)."""
        return p

    def check(self, engine: Engine, db, p: dict) -> object:
        """Read back what a write changed (not timed); part of the digest. None: nothing."""
        return None

    def normalize(self, result: object) -> object:
        """Result in the form compared across engines (before results.canonical)."""
        return result

    def pool_needed(self, runs: int) -> int:
        return self.warmup + runs * self.iterations


# --- helpers for the engine methods ------------------------------------------


def parse_times(p: dict, *keys: str) -> dict:
    """ISO 8601 strings from the pool → aware datetimes."""
    return {**p, **{k: datetime.fromisoformat(p[k]) for k in keys}}


# Large deletes run in batches of this many rows in every engine (test-scenarios.md §3).
BATCH = 10_000
PLACEHOLDER = re.compile(r"%\((\w+)\)s")


@cache
def _placeholders(query: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(PLACEHOLDER.findall(query)))


def bind(query: str, params: dict | None) -> dict:
    """Only the parameters the statement uses: the driver never sees the other values of the
    parameter set (lists, documents), which MariaDB's binary protocol may reject."""
    params = params or {}
    return {name: params[name] for name in _placeholders(query)}


def sql_run(cur, query: str, params: dict | None = None):
    """cursor.execute with the parameters the statement uses; returns the cursor."""
    cur.execute(query, bind(query, params) or ())  # mariadb: no parameters must be a tuple
    return cur


def sql_in(p: dict, key: str) -> str:
    """Placeholders for `IN (…)` over the list p[key]; adds its items to p as key_0, key_1, …
    (MariaDB has no array parameters). Call in setup()."""
    names = [f"{key}_{i}" for i in range(len(p[key]))]
    p.update(zip(names, p[key], strict=True))
    return ", ".join(f"%({name})s" for name in names)


def sql_rows(conn, query: str, params: dict | None = None) -> Rows:
    """SELECT with %(name)s parameters (psycopg and mariadb); rows as dicts; commits."""
    cur = sql_run(conn.cursor(), query, params)
    columns = [d[0] for d in cur.description]
    rows = [dict(zip(columns, row, strict=True)) for row in cur.fetchall()]
    cur.close()
    conn.commit()
    return rows


def sql_execute(conn, query: str, params: dict | None = None) -> int:
    """INSERT / UPDATE / DELETE; returns the affected row count; commits."""
    cur = sql_run(conn.cursor(), query, params)
    count = cur.rowcount
    cur.close()
    conn.commit()
    return count


def sql_transaction(conn, queries: list[str], params: dict) -> int:
    """Several INSERT / UPDATE / DELETE in one transaction, all with the same parameters;
    returns the total affected row count; commits once."""
    cur = conn.cursor()
    count = 0
    for query in queries:
        count += sql_run(cur, query, params).rowcount
    cur.close()
    conn.commit()
    return count


def sql_delete_batches(conn, query: str, params: dict) -> int:
    """Repeat a DELETE of at most BATCH rows, committing each batch, until fewer were left.
    Returns the rows deleted in all batches."""
    total = 0
    while True:
        deleted = sql_execute(conn, query, params)
        total += deleted
        if deleted < BATCH:
            return total


def mongo_delete_batches(collection, query: dict) -> int:
    """MongoDB counterpart of sql_delete_batches: delete the matching documents BATCH ids at
    a time (each deleteMany its own write) until fewer were left. Returns the deleted count."""
    total = 0
    while True:
        ids = [doc["_id"] for doc in collection.find(query, {"_id": 1}).limit(BATCH)]
        if ids:
            total += collection.delete_many({"_id": {"$in": ids}}).deleted_count
        if len(ids) < BATCH:
            return total


def snake(name: str) -> str:
    return "id" if name == "_id" else re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def snake_keys(doc: dict | None) -> dict | None:
    """A MongoDB document or Neo4j properties map with SQL column names (top level)."""
    return None if doc is None else {snake(k): v for k, v in doc.items()}
