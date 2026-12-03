import json
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from functools import partial
from pathlib import Path

import pymongo
from pymongo import MongoClient, monitoring
from pymongo.database import Database
from pymongo.errors import PyMongoError

from dbbench.engines import mongo_docs
from dbbench.engines.base import (
    INDEX_PREFIX,
    EngineAdapter,
    SchemaObjects,
    explained,
    stopwatch,
)
from dbbench.model import Engine

# Commands whose plan is captured (insert is recorded too; MongoDB cannot explain it).
RECORDED = {"find", "aggregate", "count", "distinct", "update", "delete", "findAndModify", "insert"}
# Fields the driver adds to a command; explain takes the command without them.
DRIVER_FIELDS = {
    "lsid", "$db", "$clusterTime", "txnNumber", "autocommit", "startTransaction",
    "$readPreference", "readConcern", "writeConcern", "maxTimeMS",
}  # fmt: skip
OP_TYPES = ("reads", "writes", "commands")


class CommandRecorder(monitoring.CommandListener):
    def __init__(self) -> None:
        self.commands: list[dict] = []

    def started(self, event: monitoring.CommandStartedEvent) -> None:
        if event.command_name in RECORDED:
            command = {k: v for k, v in event.command.items() if k not in DRIVER_FIELDS}
            self.commands.append(command)

    def succeeded(self, event: monitoring.CommandSucceededEvent) -> None:
        pass

    def failed(self, event: monitoring.CommandFailedEvent) -> None:
        pass


class MongoAdapter(EngineAdapter):
    engine = Engine.MONGO

    def connect(self) -> None:
        self.client = self._client()
        self.db = self.client[self.settings.db_name]
        self.timeout_s: float | None = None
        self.client.admin.command("ping")  # MongoClient connects lazily – fail here, not later

    def _client(self, **options: object) -> MongoClient:
        s = self.settings
        timeout_ms = s.connect_timeout_s * 1000
        # directConnection: the replica set member is advertised as mongo:27017,
        # which does not resolve from the host
        return MongoClient(
            host=s.mongo_host,
            port=s.mongo_port,
            directConnection=True,
            connectTimeoutMS=timeout_ms,
            serverSelectionTimeoutMS=timeout_ms,
            **options,
        )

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

    def telemetry_snapshot(self) -> dict[str, float]:
        """Server-wide counters (MongoDB has none per connection); latency in µs."""
        status = self.client.admin.command("serverStatus")
        latencies = status["opLatencies"]
        executor = status["metrics"]["queryExecutor"]
        document = status["metrics"]["document"]
        cache = status["wiredTiger"]["cache"]
        return {
            "ops": float(sum(latencies[t]["ops"] for t in OP_TYPES)),
            "exec_ms": sum(latencies[t]["latency"] for t in OP_TYPES) / 1000,
            "keys_examined": float(executor["scanned"]),
            "docs_examined": float(executor["scannedObjects"]),
            **{
                f"docs_{k}": float(document[k])
                for k in ("returned", "inserted", "updated", "deleted")
            },
            "cache_pages_requested": float(cache["pages requested from the cache"]),
            "cache_pages_read": float(cache["pages read into cache"]),
        }

    def capture_plans(self, run: Callable[[object], object]) -> list[dict]:
        """The call runs on a second client with a command listener, so the measured client
        carries no listener."""
        recorder = CommandRecorder()
        with self._client(event_listeners=[recorder]) as client:
            run(client[self.settings.db_name])
        return [explained(c, None, partial(self._plan, c)) for c in recorder.commands]

    def _plan(self, command: dict) -> object:
        # executionStats runs reads; updates and deletes are planned, not applied
        return self.db.command("explain", command, verbosity="executionStats")

    def storage(self) -> dict[str, int]:
        self.client.admin.command("fsync")  # checkpoint, so storageSize is what is on disk
        stats = self.db.command("dbStats")
        return {
            "data_bytes": int(stats["dataSize"]),  # uncompressed
            "table_bytes": int(stats["storageSize"]),
            "index_bytes": int(stats["indexSize"]),
        }

    def server_settings(self) -> dict[str, object]:
        cache = self.client.admin.command("serverStatus")["wiredTiger"]["cache"]
        return {"wiredtiger_cache_bytes": cache["maximum bytes configured"]}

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
