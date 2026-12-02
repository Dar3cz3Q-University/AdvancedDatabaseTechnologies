import psycopg
from psycopg import sql

from dbbench.engines.base import INDEX_PREFIX, EngineAdapter, SchemaObjects, split_statements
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

    def create_schema(self) -> None:
        self._run_file("schema.sql")

    def drop_schema(self) -> None:
        self._run_file("drop.sql")

    def create_indexes(self) -> None:
        self._run_file("indexes.sql")

    def drop_indexes(self) -> None:
        with self.conn.cursor() as cur:
            for name in self._index_names():
                cur.execute(sql.SQL("DROP INDEX {}").format(sql.Identifier(name)))
        self.conn.commit()

    def schema_objects(self) -> SchemaObjects:
        with self.conn.cursor() as cur:
            # spatial_ref_sys belongs to PostGIS, not to the schema
            cur.execute(
                "SELECT tablename FROM pg_tables"
                " WHERE schemaname = 'public' AND tablename <> 'spatial_ref_sys'"
            )
            tables = {name for (name,) in cur.fetchall()}
        return SchemaObjects(structures=tables, indexes=self._index_names())

    def _index_names(self) -> set[str]:
        with self.conn.cursor() as cur:
            cur.execute(
                "SELECT indexname FROM pg_indexes"
                " WHERE schemaname = 'public' AND left(indexname, %s) = %s",
                (len(INDEX_PREFIX), INDEX_PREFIX),
            )
            return {name for (name,) in cur.fetchall()}

    def _run_file(self, name: str) -> None:
        with self.conn.cursor() as cur:
            for statement in split_statements(self.schema_file(name).read_text()):
                cur.execute(statement)
        self.conn.commit()
