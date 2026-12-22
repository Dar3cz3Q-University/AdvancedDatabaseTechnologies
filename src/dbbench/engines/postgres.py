from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any, LiteralString, cast

import psycopg
from psycopg import sql

from dbbench.datagen.files import TABLES, csv_path
from dbbench.engines.base import (
    INDEX_PREFIX,
    SQL_WRITE,
    EngineAdapter,
    RecordingConnection,
    SchemaObjects,
    explained,
    split_statements,
    stopwatch,
)
from dbbench.model import Engine

COPY_CHUNK = 1 << 20

# Totals over the statements of this database (pg_stat_statements needs
# shared_preload_libraries, see docker-compose.yml). The snapshot query leaves itself out:
# query_id of the backend's running statement is the snapshot's own.
SNAPSHOT = """
SELECT coalesce(sum(calls), 0) AS statements,
       coalesce(sum(total_exec_time), 0) AS exec_ms,
       coalesce(sum(rows), 0) AS rows,
       coalesce(sum(shared_blks_hit), 0) AS blks_hit,
       coalesce(sum(shared_blks_read), 0) AS blks_read,
       coalesce(sum(shared_blks_dirtied), 0) AS blks_dirtied,
       coalesce(sum(shared_blks_written), 0) AS blks_written,
       coalesce(sum(temp_blks_read + temp_blks_written), 0) AS temp_blks,
       coalesce(sum(wal_bytes), 0) AS wal_bytes
FROM pg_stat_statements(false)
WHERE dbid = (SELECT oid FROM pg_database WHERE datname = current_database())
  AND queryid IS DISTINCT FROM (SELECT query_id FROM pg_stat_activity WHERE pid = pg_backend_pid())
"""
SETTINGS = [
    "shared_buffers", "effective_cache_size", "work_mem", "max_parallel_workers_per_gather",
    "jit", "synchronous_commit", "shared_preload_libraries",
]  # fmt: skip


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
            # psycopg prepares a repeated statement and PostgreSQL may then switch to a generic
            # plan, which ignores the parameters: not the plan that EXPLAIN shows
            prepare_threshold=None,
        )
        self.stat_statements = False  # extension created on the first snapshot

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

    def telemetry_snapshot(self) -> dict[str, float]:
        if not self.stat_statements:
            self.conn.execute("CREATE EXTENSION IF NOT EXISTS pg_stat_statements")
            self.stat_statements = True
        with self.conn.cursor() as cur:
            cur.execute(SNAPSHOT)
            names = [d.name for d in cur.description]
            values = cur.fetchone()
        self.conn.commit()
        return {name: float(value) for name, value in zip(names, values, strict=True)}

    def capture_plans(self, run: Callable[[object], object]) -> list[dict]:
        recorder = RecordingConnection(self.conn)
        run(recorder)
        plans = []
        for query, params in recorder.statements:
            text = query.as_string(self.conn) if isinstance(query, sql.Composable) else str(query)
            plans.append(explained(text, params, partial(self._plan, text, params)))
        return plans

    def _plan(self, query: str, params: Any) -> object:
        options = "FORMAT JSON" if SQL_WRITE.search(query) else "ANALYZE, BUFFERS, FORMAT JSON"
        try:
            # client-side binding: the statement is sent with the values in it, as EXPLAIN
            # cannot always take server-side parameters
            with psycopg.ClientCursor(self.conn) as cur:
                cur.execute(cast(LiteralString, f"EXPLAIN ({options}) {query}"), params)
                (plan,) = cur.fetchone()
                return plan
        finally:
            self.conn.rollback()

    def storage(self) -> dict[str, int]:
        with self.conn.cursor() as cur:
            cur.execute(
                "SELECT pg_database_size(current_database()),"
                " sum(pg_table_size(t::regclass)), sum(pg_indexes_size(t::regclass))"
                " FROM unnest(%s::text[]) AS t",
                (TABLES,),
            )
            database, tables, indexes = cur.fetchone()
        self.conn.commit()
        return {
            "database_bytes": int(database),
            "table_bytes": int(tables),
            "index_bytes": int(indexes),
        }

    def server_settings(self) -> dict[str, object]:
        with self.conn.cursor() as cur:
            cur.execute(
                "SELECT name, current_setting(name) FROM unnest(%s::text[]) AS name", (SETTINGS,)
            )
            settings = dict(cur.fetchall())
        self.conn.commit()
        return settings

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
