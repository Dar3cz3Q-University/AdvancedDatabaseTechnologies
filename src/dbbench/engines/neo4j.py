from pathlib import Path

from neo4j import GraphDatabase, Query, Session
from neo4j.exceptions import Neo4jError

from dbbench.datagen.files import TABLES, read_table
from dbbench.engines.base import (
    INDEX_PREFIX,
    EngineAdapter,
    SchemaObjects,
    split_statements,
    stopwatch,
)
from dbbench.engines.neo4j_load import LOAD, NODE_LABEL, RELATIONSHIP_TYPE
from dbbench.model import Engine

# Index population runs in the background; wait at most this long for it to finish.
AWAIT_INDEXES_S = 3600
LOAD_BATCH = 10_000  # rows per transaction


class Neo4jSession:
    """What Neo4j scenario methods get: one long-lived session; every query runs in its own
    auto-commit transaction with the call timeout."""

    def __init__(self, session: Session) -> None:
        self.session = session
        self.timeout: float | None = None

    def run(self, query: str, params: dict | None = None) -> list[dict]:
        """Run and fully read the result."""
        return self.session.run(Query(query, timeout=self.timeout), params or {}).data()

    def execute(self, query: str, params: dict | None = None):
        """Run a write; returns its counters (nodes_created, …)."""
        return self.session.run(Query(query, timeout=self.timeout), params or {}).consume().counters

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
        with self.driver.session() as session:
            session.run(
                "MATCH (n) CALL (n) { DETACH DELETE n } IN TRANSACTIONS OF 10000 ROWS"
            ).consume()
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
