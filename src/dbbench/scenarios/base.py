"""Base class of a scenario (architecture.md §3.2) and helpers for the engine methods.

A scenario implements one method per engine: postgres, mariadb, mongo, neo4j. A method gets
the adapter's handle and the prepared parameters, does only the measured work (fully reads
the result, commits) and returns the rows (list of dicts) or, for writes, the number of rows
or documents changed. Keys of returned dicts are snake_case in every engine, so results can be
compared (see results.canonical).
"""

import re
from datetime import datetime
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


def sql_rows(conn, query: str, params: dict | None = None) -> Rows:
    """SELECT with %(name)s parameters (psycopg and mariadb); rows as dicts; commits."""
    cur = conn.cursor()
    cur.execute(query, params or {})
    columns = [d[0] for d in cur.description]
    rows = [dict(zip(columns, row, strict=True)) for row in cur.fetchall()]
    cur.close()
    conn.commit()
    return rows


def sql_execute(conn, query: str, params: dict | None = None) -> int:
    """INSERT / UPDATE / DELETE; returns the affected row count; commits."""
    cur = conn.cursor()
    cur.execute(query, params or {})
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
        cur.execute(query, params)
        count += cur.rowcount
    cur.close()
    conn.commit()
    return count


def snake(name: str) -> str:
    return "id" if name == "_id" else re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def snake_keys(doc: dict | None) -> dict | None:
    """A MongoDB document or Neo4j properties map with SQL column names (top level)."""
    return None if doc is None else {snake(k): v for k, v in doc.items()}
