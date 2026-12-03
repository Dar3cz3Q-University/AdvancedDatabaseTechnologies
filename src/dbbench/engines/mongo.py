import json
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path

import pymongo
from pymongo import MongoClient
from pymongo.database import Database
from pymongo.errors import PyMongoError

from dbbench.engines import mongo_docs
from dbbench.engines.base import INDEX_PREFIX, EngineAdapter, SchemaObjects, stopwatch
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
        self.timeout_s: float | None = None
        self.client.admin.command("ping")  # MongoClient connects lazily – fail here, not later

    def close(self) -> None:
        self.client.close()

    def server_version(self) -> str:
        version = self.client.server_info()["version"]
        hello = self.client.admin.command("hello")
        role = "PRIMARY" if hello.get("isWritablePrimary") else "not primary"
        return f"MongoDB {version}, replica set {hello.get('setName', '-')} ({role})"

    def create_schema(self) -> None:
        schema = self._load("schema.json")
        for name in schema["collections"]:
            self.db.create_collection(name)
        self._create(schema["indexes"])

    def drop_schema(self) -> None:
        self.client.drop_database(self.settings.db_name)

    def create_indexes(self) -> None:
        self._create(self._load("indexes.json")["indexes"])

    def drop_indexes(self) -> None:
        for collection, index in self._indexes_by_collection():
            self.db[collection].drop_index(index)

    def schema_objects(self) -> SchemaObjects:
        return SchemaObjects(
            structures=set(self.db.list_collection_names()),
            indexes={index for _, index in self._indexes_by_collection()},
        )

    @property
    def handle(self) -> Database:
        return self.db

    def set_call_timeout(self, seconds: float | None) -> None:
        self.timeout_s = seconds

    def call_scope(self) -> AbstractContextManager:
        # client-side operation timeout: a deadline for everything inside the block
        return nullcontext() if self.timeout_s is None else pymongo.timeout(self.timeout_s)

    def rollback(self) -> None:
        pass  # no open transaction outside the scenario's own `with` blocks

    def is_timeout(self, error: Exception) -> bool:
        return isinstance(error, PyMongoError) and error.timeout

    def load(self, directory: Path) -> dict[str, float]:
        """insert_many in batches of documents built from the CSV files (reading the files
        and joining child tables is not timed; building the dicts is)."""
        times: dict[str, float] = {}
        for name, frame in mongo_docs.collections(directory):
            with stopwatch(times, name):
                for documents in mongo_docs.batches(frame):
                    self.db[name].insert_many(documents)
        return times

    def counts(self) -> dict[str, int]:
        result = {}
        for table, (collection, field) in mongo_docs.TABLE_LOCATION.items():
            if field is None:
                result[table] = self.db[collection].count_documents({})
                continue
            size = {"$size": {"$ifNull": [f"${field}", []]}}
            total = list(
                self.db[collection].aggregate([{"$group": {"_id": None, "n": {"$sum": size}}}])
            )
            result[table] = total[0]["n"] if total else 0
        return result

    def _indexes_by_collection(self) -> list[tuple[str, str]]:
        return [
            (collection, index["name"])
            for collection in self.db.list_collection_names()
            for index in self.db[collection].list_indexes()
            if index["name"].startswith(INDEX_PREFIX)
        ]

    def _create(self, specs: list[dict]) -> None:
        for spec in specs:
            self.db[spec["collection"]].create_index(
                [tuple(key) for key in spec["keys"]],
                name=spec["name"],
                unique=spec.get("unique", False),
            )

    def _load(self, name: str) -> dict:
        return json.loads(self.schema_file(name).read_text())
