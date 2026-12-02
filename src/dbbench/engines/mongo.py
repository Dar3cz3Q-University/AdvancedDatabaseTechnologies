from pymongo import MongoClient

from dbbench.engines.base import EngineAdapter
from dbbench.model import Engine


class MongoAdapter(EngineAdapter):
    engine = Engine.MONGO

    def connect(self) -> None:
        s = self.settings
        timeout_ms = s.connect_timeout_s * 1000
        # directConnection: the replica set member is advertised as mongo:27017,
        # which does not resolve from the host
        self.client = MongoClient(
            host=s.mongo_host,
            port=s.mongo_port,
            directConnection=True,
            connectTimeoutMS=timeout_ms,
            serverSelectionTimeoutMS=timeout_ms,
        )
        self.db = self.client[s.db_name]

    def close(self) -> None:
        self.client.close()

    def server_version(self) -> str:
        version = self.client.server_info()["version"]
        hello = self.client.admin.command("hello")
        role = "PRIMARY" if hello.get("isWritablePrimary") else "not primary"
        return f"MongoDB {version}, replica set {hello.get('setName', '-')} ({role})"
