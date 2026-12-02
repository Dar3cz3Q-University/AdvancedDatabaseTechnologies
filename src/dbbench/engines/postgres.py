import psycopg

from dbbench.engines.base import EngineAdapter
from dbbench.model import Engine


class PostgresAdapter(EngineAdapter):
    engine = Engine.POSTGRES

    def connect(self) -> None:
        s = self.settings
        self.conn = psycopg.connect(
            host=s.postgres_host,
            port=s.postgres_port,
            user=s.db_user,
            password=s.db_password,
            dbname=s.db_name,
            connect_timeout=s.connect_timeout_s,
        )

    def close(self) -> None:
        self.conn.close()

    def server_version(self) -> str:
        with self.conn.cursor() as cur:
            cur.execute("SELECT current_setting('server_version'), postgis_lib_version()")
            pg, postgis = cur.fetchone()
        return f"PostgreSQL {pg}, PostGIS {postgis}"
