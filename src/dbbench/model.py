from enum import StrEnum


class Engine(StrEnum):
    POSTGRES = "postgres"
    MARIADB = "mariadb"
    MONGO = "mongo"
    NEO4J = "neo4j"


class Op(StrEnum):
    """CRUD operation; also the order in which a session runs the scenarios."""

    READ = "read"
    CREATE = "create"
    UPDATE = "update"
    DELETE = "delete"


class Level(StrEnum):
    EASY = "easy"
    MEDIUM = "medium"
    ADVANCED = "advanced"


class Phase(StrEnum):
    NO_INDEXES = "no_indexes"
    INDEXES = "indexes"
