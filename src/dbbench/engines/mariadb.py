import json
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

import mariadb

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

ER_STATEMENT_TIMEOUT = 1969  # max_statement_time exceeded

# Session status counters (Innodb_* exist only server-wide; the runner is the only client).
STATUS = [
    "Handler_read_first", "Handler_read_key", "Handler_read_next", "Handler_read_prev",
    "Handler_read_rnd", "Handler_read_rnd_next", "Handler_write", "Handler_update",
    "Handler_delete", "Select_scan", "Select_full_join", "Sort_merge_passes",
    "Created_tmp_disk_tables", "Innodb_buffer_pool_read_requests", "Innodb_buffer_pool_reads",
]  # fmt: skip
# Statements of this connection (performance_schema, see docker-compose.yml); time in ps.
STATEMENTS = """
SELECT COALESCE(SUM(COUNT_STAR), 0), COALESCE(SUM(SUM_TIMER_WAIT), 0),
       COALESCE(SUM(SUM_ROWS_EXAMINED), 0), COALESCE(SUM(SUM_ROWS_SENT), 0),
       COALESCE(SUM(SUM_ROWS_AFFECTED), 0)
FROM performance_schema.events_statements_summary_by_thread_by_event_name
WHERE THREAD_ID = ?
"""
SETTINGS = [
    "innodb_buffer_pool_size", "innodb_flush_log_at_trx_commit", "tmp_table_size",
    "join_buffer_size", "sort_buffer_size", "performance_schema",
]  # fmt: skip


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
            local_infile=True,  # LOAD DATA LOCAL INFILE reads the CSV on the client side
        )
        self.thread_id: int | None = None  # performance_schema id of this connection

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

    @property
    def handle(self) -> mariadb.Connection:
        return self.conn

    def set_call_timeout(self, seconds: float | None) -> None:
        self._run([f"SET SESSION max_statement_time = {0 if seconds is None else float(seconds)}"])

    def rollback(self) -> None:
        self.conn.rollback()

    def is_timeout(self, error: Exception) -> bool:
        return getattr(error, "errno", None) == ER_STATEMENT_TIMEOUT

    def telemetry_snapshot(self) -> dict[str, float]:
        if self.thread_id is None:
            (self.thread_id,) = self._query(
                "SELECT THREAD_ID FROM performance_schema.threads"
                " WHERE PROCESSLIST_ID = CONNECTION_ID()"
            )[0]
        status = self._query(
            "SELECT VARIABLE_NAME, VARIABLE_VALUE FROM information_schema.SESSION_STATUS"
            f" WHERE VARIABLE_NAME IN ({', '.join('?' * len(STATUS))})",
            tuple(name.upper() for name in STATUS),
        )
        statements, timer_ps, examined, sent, affected = self._query(STATEMENTS, (self.thread_id,))[
            0
        ]
        self.conn.commit()
        return {
            "statements": float(statements),
            "exec_ms": float(timer_ps) / 1e9,
            "rows_examined": float(examined),
            "rows_sent": float(sent),
            "rows_affected": float(affected),
            **{name.lower(): float(value) for name, value in status},
        }

    def capture_plans(self, run: Callable[[object], object]) -> list[dict]:
        recorder = RecordingConnection(self.conn)
        run(recorder)
        return [
            explained(query, params, partial(self._plan, str(query), params))
            for query, params in recorder.statements
        ]

    def _plan(self, query: str, params: Any) -> object:
        explain = "EXPLAIN FORMAT=JSON" if SQL_WRITE.search(query) else "ANALYZE FORMAT=JSON"
        try:
            (plan,) = self._query(f"{explain} {query}", params or ())[0]
            return json.loads(plan)
        except json.JSONDecodeError:  # geometry constants are printed as raw bytes: keep the text
            return plan.encode(errors="replace").decode()
        finally:
            self.conn.rollback()

    def storage(self) -> dict[str, int]:
        """InnoDB estimates; index_bytes leaves out the primary key (it holds the rows)."""
        tables, indexes = self._query(
            "SELECT COALESCE(SUM(DATA_LENGTH), 0), COALESCE(SUM(INDEX_LENGTH), 0)"
            " FROM information_schema.TABLES WHERE TABLE_SCHEMA = DATABASE()"
        )[0]
        return {"table_bytes": int(tables), "index_bytes": int(indexes)}

    def server_settings(self) -> dict[str, object]:
        rows = self._query(
            "SELECT VARIABLE_NAME, VARIABLE_VALUE FROM information_schema.GLOBAL_VARIABLES"
            f" WHERE VARIABLE_NAME IN ({', '.join('?' * len(SETTINGS))})",
            tuple(name.upper() for name in SETTINGS),
        )
        return {name.lower(): value for name, value in rows}

    def load(self, directory: Path) -> dict[str, float]:
        times: dict[str, float] = {}
        cur = self.conn.cursor()
        for table in TABLES:
            with stopwatch(times, table):
                cur.execute(load_data_statement(csv_path(directory, table), table))
                # read before COMMIT, which clears them; e.g. a truncated value
                cur.execute("SHOW WARNINGS LIMIT 5")
                warnings = cur.fetchall()
                if warnings:
                    raise RuntimeError(f"LOAD DATA {table}: {warnings}")
                self.conn.commit()
        cur.close()
        with stopwatch(times, "analyze"):
            self._query("ANALYZE TABLE " + ", ".join(f"`{t}`" for t in TABLES))
        return times

    def counts(self) -> dict[str, int]:
        return {t: self._query(f"SELECT COUNT(*) FROM `{t}`")[0][0] for t in TABLES}

    def _indexes_by_table(self) -> list[tuple[str, str]]:
        return self._query(
            "SELECT DISTINCT table_name, index_name FROM information_schema.statistics"
            " WHERE table_schema = DATABASE() AND LEFT(index_name, ?) = ?",
            (len(INDEX_PREFIX), INDEX_PREFIX),
        )

    def _query(self, query: str, params: tuple | dict = ()) -> list[tuple]:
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


def load_data_statement(path: Path, table: str) -> str:
    """LOAD DATA for one CSV file (format: datagen/generator.py). Every field goes through a
    user variable: an empty field becomes NULL, `location` (WKT) becomes a point in SRID 4326."""
    with open(path, encoding="utf-8") as f:
        columns = f.readline().strip().split(",")
    assignments = ", ".join(
        f"`{c}` = ST_GeomFromText(@{c}, 4326)" if c == "location" else f"`{c}` = NULLIF(@{c}, '')"
        for c in columns
    )
    file = str(path.resolve()).replace("\\", "\\\\").replace("'", "\\'")
    return (
        f"LOAD DATA LOCAL INFILE '{file}' INTO TABLE `{table}` CHARACTER SET utf8mb4"
        " FIELDS TERMINATED BY ',' OPTIONALLY ENCLOSED BY '\"' ESCAPED BY ''"
        " LINES TERMINATED BY '\\n' IGNORE 1 LINES"
        f" ({', '.join('@' + c for c in columns)}) SET {assignments}"
    )
