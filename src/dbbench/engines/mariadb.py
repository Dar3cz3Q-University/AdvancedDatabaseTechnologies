from pathlib import Path

import mariadb

from dbbench.datagen.files import TABLES, csv_path
from dbbench.engines.base import (
    INDEX_PREFIX,
    EngineAdapter,
    SchemaObjects,
    split_statements,
    stopwatch,
)
from dbbench.model import Engine

ER_STATEMENT_TIMEOUT = 1969  # max_statement_time exceeded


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
