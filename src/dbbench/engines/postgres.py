from pathlib import Path

import psycopg
from psycopg import sql

from dbbench.datagen.files import TABLES, csv_path
from dbbench.engines.base import (
    INDEX_PREFIX,
    EngineAdapter,
    SchemaObjects,
    split_statements,
    stopwatch,
)
from dbbench.model import Engine

COPY_CHUNK = 1 << 20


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
            options="-c timezone=UTC",  # the CSV timestamps are UTC without an offset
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

    @property
    def handle(self) -> psycopg.Connection:
        return self.conn

    def set_call_timeout(self, seconds: float | None) -> None:
        ms = 0 if seconds is None else int(seconds * 1000)  # 0 = no limit
        self.conn.execute(sql.SQL("SET statement_timeout = {}").format(sql.Literal(ms)))
        self.conn.commit()

    def rollback(self) -> None:
        self.conn.rollback()

    def is_timeout(self, error: Exception) -> bool:
        return isinstance(error, psycopg.errors.QueryCanceled)

    def load(self, directory: Path) -> dict[str, float]:
        """COPY FROM STDIN per table (client side: the file does not need to be on the server).
        `location` comes as WKT text, which geography accepts as SRID 4326."""
        times: dict[str, float] = {}
        with self.conn.cursor() as cur:
            for table in TABLES:
                with stopwatch(times, table), open(csv_path(directory, table), "rb") as f:
                    columns = f.readline().decode().strip().split(",")
                    f.seek(0)
                    copy_sql = sql.SQL("COPY {} ({}) FROM STDIN (FORMAT csv, HEADER true)").format(
                        sql.Identifier(table), sql.SQL(", ").join(map(sql.Identifier, columns))
                    )
                    with cur.copy(copy_sql) as copy:
                        while chunk := f.read(COPY_CHUNK):
                            copy.write(chunk)
                    # ids come from the files; move the identity sequence past them
                    cur.execute(
                        sql.SQL(
                            "SELECT setval(pg_get_serial_sequence({}, 'id'), max(id)) FROM {}"
                        ).format(sql.Literal(table), sql.Identifier(table))
                    )
                    self.conn.commit()
        with stopwatch(times, "vacuum_analyze"):
            self.conn.autocommit = True  # VACUUM cannot run inside a transaction
            try:
                self.conn.execute("VACUUM (ANALYZE)")
            finally:
                self.conn.autocommit = False
        return times

    def counts(self) -> dict[str, int]:
        with self.conn.cursor() as cur:
            result = {}
            for table in TABLES:
                cur.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table)))
                (result[table],) = cur.fetchone()
        self.conn.commit()
        return result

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
