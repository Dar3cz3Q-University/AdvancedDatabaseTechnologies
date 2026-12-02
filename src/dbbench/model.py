from enum import StrEnum


class Engine(StrEnum):
    POSTGRES = "postgres"
    MARIADB = "mariadb"
    MONGO = "mongo"
    NEO4J = "neo4j"
