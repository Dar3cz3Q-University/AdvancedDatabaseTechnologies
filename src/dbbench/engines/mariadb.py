import mariadb

from dbbench.engines.base import EngineAdapter
from dbbench.model import Engine


class MariaDbAdapter(EngineAdapter):
    engine = Engine.MARIADB

    def connect(self) -> None:
        s = self.settings
        self.conn = mariadb.connect(
            host=s.mariadb_host,
            port=s.mariadb_port,
            user=s.db_user,
            password=s.db_password,
            database=s.db_name,
            connect_timeout=s.connect_timeout_s,
        )

    def close(self) -> None:
        self.conn.close()

    def server_version(self) -> str:
        cur = self.conn.cursor()
        cur.execute("SELECT VERSION()")
        (version,) = cur.fetchone()
        cur.close()
        return f"MariaDB {version}"
