from dbbench.config import Settings
from dbbench.engines.base import EngineAdapter
from dbbench.engines.mariadb import MariaDbAdapter
from dbbench.engines.mongo import MongoAdapter
from dbbench.engines.neo4j import Neo4jAdapter
from dbbench.engines.postgres import PostgresAdapter
from dbbench.model import Engine

ADAPTERS: dict[Engine, type[EngineAdapter]] = {
    Engine.POSTGRES: PostgresAdapter,
    Engine.MARIADB: MariaDbAdapter,
    Engine.MONGO: MongoAdapter,
    Engine.NEO4J: Neo4jAdapter,
}


def get_adapter(engine: Engine, settings: Settings) -> EngineAdapter:
    return ADAPTERS[engine](settings)
