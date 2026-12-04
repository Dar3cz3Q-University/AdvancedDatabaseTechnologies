import re
from collections.abc import Callable
from functools import partial
from pathlib import Path

from neo4j import GraphDatabase, Query, Result, ResultSummary, Session
from neo4j.exceptions import Neo4jError

from dbbench.datagen.files import TABLES, read_table
from dbbench.engines.base import (
    INDEX_PREFIX,
    EngineAdapter,
    SchemaObjects,
    explained,
    split_statements,
    stopwatch,
)
from dbbench.engines.neo4j_load import LOAD, NODE_LABEL, RELATIONSHIP_TYPE
from dbbench.model import Engine

# Index population runs in the background; wait at most this long for it to finish.
AWAIT_INDEXES_S = 3600
LOAD_BATCH = 10_000  # rows per transaction
# Queries that change data: EXPLAIN (not executed) instead of PROFILE
CYPHER_WRITE = re.compile(r"\b(CREATE|MERGE|SET|DELETE|REMOVE)\b", re.IGNORECASE)
COUNTERS = (
    "nodes_created", "nodes_deleted", "relationships_created", "relationships_deleted",
    "properties_set",
)  # fmt: skip
SETTINGS = [
    "server.memory.heap.initial_size", "server.memory.heap.max_size",
    "server.memory.pagecache.size", "db.transaction.timeout",
]  # fmt: skip


class Neo4jSession:
    """What Neo4j scenario methods get: one long-lived session; every query runs in its own
    auto-commit transaction with the call timeout."""

    def __init__(self, session: Session) -> None:
        self.session = session
        self.timeout: float | None = None
        self.summaries: list[ResultSummary] = []  # taken by Neo4jAdapter.telemetry_snapshot
        self.statements: list[tuple[str, dict]] | None = None  # a list while capturing plans

    def run(self, query: str, params: dict | None = None) -> list[dict]:
        """Run and fully read the result."""
        result = self._run(query, params)
        records = result.data()
        self.summaries.append(result.consume())
        return records

    def execute(self, query: str, params: dict | None = None):
        """Run a write; returns its counters (nodes_created, …)."""
        summary = self._run(query, params).consume()
        self.summaries.append(summary)
        return summary.counters

    def _run(self, query: str, params: dict | None) -> Result:
        params = params or {}
        if self.statements is not None:
            self.statements.append((query, params))
        return self.session.run(Query(query, timeout=self.timeout), params)

    def close(self) -> None:
        self.session.close()


class Neo4jAdapter(EngineAdapter):
    engine = Engine.NEO4J

    def connect(self) -> None:
        s = self.settings
        self.driver = GraphDatabase.driver(
            f"bolt://{s.neo4j_host}:{s.neo4j_bolt_port}",
            auth=("neo4j", s.neo4j_password),
            connection_timeout=s.connect_timeout_s,
        )
        self.driver.verify_connectivity()
        self.session = Neo4jSession(self.driver.session())
        self.totals = dict.fromkeys(("queries", "exec_ms", *COUNTERS), 0.0)

    def close(self) -> None:
        self.session.close()
        self.driver.close()

    def server_version(self) -> str:
        agent = self.driver.get_server_info().agent
        records, _, _ = self.driver.execute_query("RETURN apoc.version() AS apoc")
        return f"{agent}, APOC {records[0]['apoc']}"

    def create_schema(self) -> None:
        self._run_file("schema.cypher")

    def drop_schema(self) -> None:
        # Community Edition has a single user database: delete the data in batches,
        # then every constraint and index (except the built-in token lookup indexes).
        # Relationships first: DETACH DELETE of a node with thousands of them (a vehicle's
        # GPS positions) would put them all in one batch and exceed the transaction memory.
        with self.driver.session() as session:
            session.run(
                "MATCH ()-[r]->() CALL (r) { DELETE r } IN TRANSACTIONS OF 10000 ROWS"
            ).consume()
            session.run("MATCH (n) CALL (n) { DELETE n } IN TRANSACTIONS OF 10000 ROWS").consume()
        for name in self._names("SHOW CONSTRAINTS YIELD name RETURN name"):
            self.driver.execute_query(f"DROP CONSTRAINT `{name}`")
        for name in self._names("SHOW INDEXES YIELD name, type WHERE type <> 'LOOKUP' RETURN name"):
            self.driver.execute_query(f"DROP INDEX `{name}`")

    def create_indexes(self) -> None:
        self._run_file("indexes.cypher")

    def drop_indexes(self) -> None:
        for name in self._index_names():
            self.driver.execute_query(f"DROP INDEX `{name}`")

    def schema_objects(self) -> SchemaObjects:
        return SchemaObjects(
            structures=self._names("SHOW CONSTRAINTS YIELD name RETURN name"),
            indexes=self._index_names(),
        )

    @property
    def handle(self) -> "Neo4jSession":
        return self.session

    def set_call_timeout(self, seconds: float | None) -> None:
        self.session.timeout = seconds

    def rollback(self) -> None:
        pass  # auto-commit transactions: a failed one is already rolled back

    def is_timeout(self, error: Exception) -> bool:
        return isinstance(error, Neo4jError) and "TimedOut" in (error.code or "")

    def telemetry_snapshot(self) -> dict[str, float]:
        """Totals of the result summaries of the queries run through the session: server
        time (until the first record + until the last, whole ms) and update counters."""
        for summary in self.session.summaries:
            self.totals["queries"] += 1
            self.totals["exec_ms"] += (summary.result_available_after or 0) + (
                summary.result_consumed_after or 0
            )
            for name in COUNTERS:
                self.totals[name] += getattr(summary.counters, name)
        self.session.summaries.clear()
        return dict(self.totals)

    def capture_plans(self, run: Callable[[object], object]) -> list[dict]:
        self.session.statements = statements = []
        try:
            run(self.session)
        finally:
            self.session.statements = None
        return [explained(q, p, partial(self._plan, q, p)) for q, p in statements]

    def _plan(self, query: str, params: dict) -> object:
        write = CYPHER_WRITE.search(query)
        prefix = "EXPLAIN" if write else "PROFILE"  # PROFILE runs the query: db hits, rows
        result = self.session.session.run(
            Query(f"{prefix} {query}", timeout=self.session.timeout), params
        )
        summary = result.consume()
        return summary.plan if write else summary.profile

    def storage(self) -> dict[str, int]:
        """Store files after a checkpoint (APOC); indexes are not included."""
        self.driver.execute_query("CALL db.checkpoint()")
        records, _, _ = self.driver.execute_query("CALL apoc.monitor.store()")
        return dict(records[0])

    def server_settings(self) -> dict[str, object]:
        records, _, _ = self.driver.execute_query(
            "SHOW SETTINGS YIELD name, value WHERE name IN $names RETURN name, value",
            {"names": SETTINGS},
        )
        return {record["name"]: record["value"] for record in records}

    def load(self, directory: Path) -> dict[str, float]:
        """UNWIND batches sent from the client: no file has to be on the server, and the CSV
        types (datetimes in UTC, dates, numbers) arrive as Cypher types. Reading the file is
        not timed."""
        times: dict[str, float] = {}
        for table in TABLES:
            frame = read_table(directory, table).drop("location", strict=False)
            with stopwatch(times, table):
                for offset in range(0, frame.height, LOAD_BATCH):
                    rows = frame.slice(offset, LOAD_BATCH).to_dicts()
                    self.driver.execute_query(LOAD[table], {"rows": rows})
        return times

    def counts(self) -> dict[str, int]:
        result = {}
        for table in TABLES:
            if table in RELATIONSHIP_TYPE:
                query = f"MATCH ()-[r:{RELATIONSHIP_TYPE[table]}]->() RETURN count(r) AS n"
            else:
                query = f"MATCH (n:{NODE_LABEL[table]}) RETURN count(n) AS n"
            records, _, _ = self.driver.execute_query(query)
            result[table] = records[0]["n"]
        return result

    def _index_names(self) -> set[str]:
        return self._names(
            "SHOW INDEXES YIELD name WHERE name STARTS WITH $prefix RETURN name",
            prefix=INDEX_PREFIX,
        )

    def _names(self, query: str, **params: object) -> set[str]:
        records, _, _ = self.driver.execute_query(query, params)
        return {record["name"] for record in records}

    def _run_file(self, name: str) -> None:
        for statement in split_statements(self.schema_file(name).read_text()):
            self.driver.execute_query(statement)
        self.driver.execute_query("CALL db.awaitIndexes($timeout)", {"timeout": AWAIT_INDEXES_S})
