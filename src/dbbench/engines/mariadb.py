import mariadb

from dbbench.engines.base import INDEX_PREFIX, EngineAdapter, SchemaObjects, split_statements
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
        (version,) = self._query("SELECT VERSION()")[0]
        return f"MariaDB {version}"

    def create_schema(self) -> None:
        self._run_file("schema.sql")

    def drop_schema(self) -> None:
        self._run_file("drop.sql")

    def create_indexes(self) -> None:
        self._run_file("indexes.sql")

    def drop_indexes(self) -> None:
        self._run(
            [f"DROP INDEX `{index}` ON `{table}`" for table, index in self._indexes_by_table()]
        )

    def schema_objects(self) -> SchemaObjects:
        tables = self._query(
            "SELECT table_name FROM information_schema.tables"
            " WHERE table_schema = DATABASE() AND table_type = 'BASE TABLE'"
        )
        return SchemaObjects(
            structures={name for (name,) in tables},
            indexes={index for _, index in self._indexes_by_table()},
        )

    def _indexes_by_table(self) -> list[tuple[str, str]]:
        return self._query(
            "SELECT DISTINCT table_name, index_name FROM information_schema.statistics"
            " WHERE table_schema = DATABASE() AND LEFT(index_name, ?) = ?",
            (len(INDEX_PREFIX), INDEX_PREFIX),
        )

    def _query(self, query: str, params: tuple = ()) -> list[tuple]:
        cur = self.conn.cursor()
        cur.execute(query, params)
        rows = cur.fetchall()
        cur.close()
        return rows

    def _run_file(self, name: str) -> None:
        self._run(split_statements(self.schema_file(name).read_text()))

    def _run(self, statements: list[str]) -> None:
        cur = self.conn.cursor()
        for statement in statements:
            cur.execute(statement)
        cur.close()
        self.conn.commit()
