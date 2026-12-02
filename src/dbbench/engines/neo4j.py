from neo4j import GraphDatabase

from dbbench.engines.base import INDEX_PREFIX, EngineAdapter, SchemaObjects, split_statements
from dbbench.model import Engine

# Index population runs in the background; wait at most this long for it to finish.
AWAIT_INDEXES_S = 3600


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

    def close(self) -> None:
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
