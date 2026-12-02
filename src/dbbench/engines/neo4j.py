from neo4j import GraphDatabase

from dbbench.engines.base import EngineAdapter
from dbbench.model import Engine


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
