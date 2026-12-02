from abc import ABC, abstractmethod
from typing import Self

from dbbench.config import Settings
from dbbench.model import Engine


class EngineAdapter(ABC):
    """Connection to one DBMS. Later steps add schema, loading, telemetry and explain."""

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

    def __enter__(self) -> Self:
        self.connect()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
