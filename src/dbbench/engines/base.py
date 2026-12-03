import re
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Self

from dbbench.config import Settings
from dbbench.model import Engine

SCHEMA_DIR = Path(__file__).resolve().parents[3] / "schema"

# Test-phase indexes are named ix_*; drop_indexes() removes exactly those.
INDEX_PREFIX = "ix_"


def split_statements(text: str) -> list[str]:
    """Split a SQL / Cypher file into statements (skips -- and // comment lines)."""
    lines = [line for line in text.splitlines() if not line.lstrip().startswith(("--", "//"))]
    return [s.strip() for s in "\n".join(lines).split(";") if s.strip()]


@contextmanager
def stopwatch(times: dict[str, float], key: str) -> Generator[None]:
    """Adds the seconds spent in the block to times[key]."""
    start = time.perf_counter()
    yield
    times[key] = times.get(key, 0.0) + time.perf_counter() - start


# SQL statements that change data: explained without executing them (no ANALYZE)
SQL_WRITE = re.compile(r"\b(INSERT|UPDATE|DELETE|MERGE)\b", re.IGNORECASE)


@dataclass(frozen=True)
class SchemaObjects:
    structures: set[str]
    """Tables (SQL), collections (MongoDB) or constraints (Neo4j)."""
    indexes: set[str]
    """Test-phase indexes (ix_*)."""


class EngineAdapter(ABC):
    """Connection to one DBMS: schema, load, measured calls, telemetry and query plans."""

    engine: Engine

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    @abstractmethod
    def connect(self) -> None: ...

    @abstractmethod
    def close(self) -> None: ...

    @abstractmethod
    def server_version(self) -> str:
        """Server version plus the features the project depends on (PostGIS, replica set, APOC)."""

    @abstractmethod
    def create_schema(self) -> None:
        """Create the always-present schema (tables, keys, constraints) in an empty database."""

    @abstractmethod
    def drop_schema(self) -> None:
        """Remove all data and schema objects. Safe to call on an empty database."""

    @abstractmethod
    def create_indexes(self) -> None:
        """Create the test-phase indexes; returns only when they are fully built."""

    @abstractmethod
    def drop_indexes(self) -> None:
        """Drop the test-phase indexes (ix_*)."""

    @abstractmethod
    def schema_objects(self) -> SchemaObjects: ...

    @abstractmethod
    def load(self, directory: Path) -> dict[str, float]:
        """Bulk-load the dataset in `directory` (data/<size>/) into the empty schema.
        Returns the seconds per step (table, collection or post-load statistics)."""

    @abstractmethod
    def counts(self) -> dict[str, int]:
        """Rows per SQL table name; embedded arrays (MongoDB) and relationships (Neo4j)
        count as the table they replace, so the result compares with manifest.json."""

    # --- measured calls (runner) ---

    @property
    @abstractmethod
    def handle(self) -> object:
        """What the scenario methods get: a psycopg / mariadb connection, a pymongo Database
        or a Neo4jSession."""

    @abstractmethod
    def set_call_timeout(self, seconds: float | None) -> None:
        """Limit every following call (statement / operation / transaction); None: no limit."""

    def call_scope(self) -> AbstractContextManager:
        """Entered around each measured call (MongoDB applies its timeout this way)."""
        return nullcontext()

    @abstractmethod
    def rollback(self) -> None:
        """Called after a failed call, so the next one starts on a clean connection."""

    def is_timeout(self, error: Exception) -> bool:
        """True when the error means the call hit the timeout from set_call_timeout()."""
        return False

    # --- telemetry (architecture.md §5) ---

    @abstractmethod
    def telemetry_snapshot(self) -> dict[str, float]:
        """Cumulative server counters of this connection (or of the server, where the engine
        has no per-connection ones). The runner stores after − before of each call."""

    @abstractmethod
    def capture_plans(self, run: Callable[[object], object]) -> list[dict]:
        """Call run(handle) with a handle that records the statements it sends, then return
        the plan of each: [{"statement", "params", "plan" | "error"}]. Reads are explained
        with execution statistics (they run again), writes without executing them."""

    @abstractmethod
    def storage(self) -> dict[str, int]:
        """Size of the data and indexes in bytes."""

    @abstractmethod
    def server_settings(self) -> dict[str, object]:
        """The server settings that matter for comparability (memory, caches)."""

    def schema_file(self, name: str) -> Path:
        return SCHEMA_DIR / self.engine / name

    def __enter__(self) -> Self:
        self.connect()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def explained(statement: object, params: object, explain: Callable[[], object]) -> dict:
    """One entry of plans/<scenario>_<phase>.json. A statement the engine cannot explain keeps
    the error in place of the plan."""
    entry = {"statement": statement, "params": params}
    try:
        entry["plan"] = explain()
    except Exception as e:
        entry["error"] = f"{type(e).__name__}: {e}"
    return entry


class RecordingConnection:
    """Wraps a psycopg / mariadb connection and records (query, params) of every statement
    run through it or its cursors; everything else goes to the real connection."""

    def __init__(self, conn) -> None:
        self._conn = conn
        self.statements: list[tuple[object, object]] = []

    def cursor(self, *args, **kwargs) -> "_RecordingCursor":
        return _RecordingCursor(self._conn.cursor(*args, **kwargs), self.statements)

    def execute(self, query, *args, **kwargs):  # psycopg's Connection.execute
        self.statements.append((query, args[0] if args else None))
        return self._conn.execute(query, *args, **kwargs)

    def __getattr__(self, name: str):
        return getattr(self._conn, name)


class _RecordingCursor:
    def __init__(self, cursor, statements: list[tuple[object, object]]) -> None:
        self._cursor = cursor
        self._statements = statements

    def execute(self, query, *args, **kwargs):  # arguments passed on as given
        self._statements.append((query, args[0] if args else None))
        result = self._cursor.execute(query, *args, **kwargs)
        return self if result is self._cursor else result  # psycopg returns the cursor

    def executemany(self, query, params_seq, *args, **kwargs):
        params_seq = list(params_seq)
        self._statements.append((query, params_seq[0] if params_seq else None))
        return self._cursor.executemany(query, params_seq, *args, **kwargs)

    def __iter__(self):
        return iter(self._cursor)

    def __enter__(self) -> "_RecordingCursor":
        self._cursor.__enter__()
        return self

    def __exit__(self, *exc: object):
        return self._cursor.__exit__(*exc)

    def __getattr__(self, name: str):
        return getattr(self._cursor, name)
