from abc import ABC, abstractmethod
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


@dataclass(frozen=True)
class SchemaObjects:
    structures: set[str]
    """Tables (SQL), collections (MongoDB) or constraints (Neo4j)."""
    indexes: set[str]
    """Test-phase indexes (ix_*)."""


class EngineAdapter(ABC):
    """Connection to one DBMS. Later steps add loading, telemetry and explain."""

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

    def schema_file(self, name: str) -> Path:
        return SCHEMA_DIR / self.engine / name

    def __enter__(self) -> Self:
        self.connect()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
