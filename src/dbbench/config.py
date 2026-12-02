from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Connection settings.

    Read from environment variables and from `.env` (the same file docker compose uses),
    so credentials and ports are defined once. Hosts default to 127.0.0.1 (app on the
    host, ports published by compose) – not "localhost", for which the MariaDB driver
    uses a Unix socket instead of TCP. Inside the devcontainer set them to the compose
    service names (postgres, mariadb, mongo, neo4j).
    """

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    db_user: str = "adt"
    db_password: str = "adt"
    db_name: str = "parcels"
    connect_timeout_s: int = 5

    postgres_host: str = "127.0.0.1"
    postgres_port: int = 5432

    mariadb_host: str = "127.0.0.1"
    mariadb_port: int = 3306

    mongo_host: str = "127.0.0.1"
    mongo_port: int = 27017

    neo4j_host: str = "127.0.0.1"
    neo4j_bolt_port: int = 7687
    neo4j_password: str = "adt-neo4j"
