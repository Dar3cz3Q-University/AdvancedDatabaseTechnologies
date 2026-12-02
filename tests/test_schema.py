import json
import re

import pytest

from dbbench.config import Settings
from dbbench.engines import get_adapter
from dbbench.engines.base import INDEX_PREFIX, SCHEMA_DIR, split_statements
from dbbench.model import Engine

INDEX_FILES = {
    Engine.POSTGRES: "indexes.sql",
    Engine.MARIADB: "indexes.sql",
    Engine.MONGO: "indexes.json",
    Engine.NEO4J: "indexes.cypher",
}


def expected_structures(engine: Engine) -> set[str]:
    match engine:
        case Engine.POSTGRES | Engine.MARIADB:
            text = (SCHEMA_DIR / engine / "schema.sql").read_text()
            return set(re.findall(r"CREATE TABLE (\w+)", text))
        case Engine.MONGO:
            return set(json.loads((SCHEMA_DIR / engine / "schema.json").read_text())["collections"])
        case Engine.NEO4J:
            text = (SCHEMA_DIR / engine / "schema.cypher").read_text()
            return set(re.findall(r"CREATE CONSTRAINT (\w+)", text))


def expected_indexes(engine: Engine) -> set[str]:
    text = (SCHEMA_DIR / engine / INDEX_FILES[engine]).read_text()
    if engine == Engine.MONGO:
        return {spec["name"] for spec in json.loads(text)["indexes"]}
    return set(re.findall(r"INDEX (\w+)", text))


# --- schema files (no database needed) ---------------------------------------


def test_relational_schemas_have_the_same_13_tables():
    assert expected_structures(Engine.POSTGRES) == expected_structures(Engine.MARIADB)
    assert len(expected_structures(Engine.POSTGRES)) == 13


def test_drop_files_list_every_table():
    for engine in (Engine.POSTGRES, Engine.MARIADB):
        drop = (SCHEMA_DIR / engine / "drop.sql").read_text()
        assert set(re.findall(r"\b[a-z_]+\b", drop)) >= expected_structures(engine)


def test_counts_of_collections_and_constraints():
    assert len(expected_structures(Engine.MONGO)) == 9
    assert len(expected_structures(Engine.NEO4J)) == 17


def test_same_unique_business_keys_in_every_model():
    def snake(name: str) -> str:
        return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()

    sql = (SCHEMA_DIR / Engine.POSTGRES / "schema.sql").read_text()
    sql_keys = re.findall(r"^\s+(\w+)\s+VARCHAR\(\d+\)\s+NOT NULL UNIQUE", sql, re.MULTILINE)

    mongo = json.loads((SCHEMA_DIR / Engine.MONGO / "schema.json").read_text())
    mongo_keys = [snake(spec["keys"][0][0]) for spec in mongo["indexes"] if spec.get("unique")]

    cypher = (SCHEMA_DIR / Engine.NEO4J / "schema.cypher").read_text()
    neo4j_keys = [snake(p) for p in re.findall(r"REQUIRE n\.(\w+) IS UNIQUE", cypher) if p != "id"]

    assert len(sql_keys) == 6
    assert sorted(sql_keys) == sorted(mongo_keys) == sorted(neo4j_keys)


@pytest.mark.parametrize("engine", list(Engine), ids=str)
def test_every_test_phase_index_is_named_with_the_prefix(engine):
    names = expected_indexes(engine)
    assert names
    assert all(name.startswith(INDEX_PREFIX) for name in names)
    if engine != Engine.MONGO:
        statements = split_statements((SCHEMA_DIR / engine / INDEX_FILES[engine]).read_text())
        assert len(statements) == len(names)


def test_split_statements_skips_comments():
    text = "-- a; comment\nCREATE TABLE a (x INT);\n// other\nCREATE TABLE b (y INT);\n"
    assert split_statements(text) == ["CREATE TABLE a (x INT)", "CREATE TABLE b (y INT)"]


# --- running database (skipped when the engine is not reachable) ------------


@pytest.fixture(params=list(Engine), ids=str)
def adapter(request):
    adapter = get_adapter(request.param, Settings())
    try:
        adapter.connect()
    except Exception as e:
        pytest.skip(f"{request.param} not reachable: {type(e).__name__}")
    yield adapter
    adapter.close()


@pytest.mark.integration
def test_schema_and_index_lifecycle(adapter):
    engine = adapter.engine
    adapter.drop_schema()
    adapter.create_schema()
    objects = adapter.schema_objects()
    assert objects.structures == expected_structures(engine)
    assert objects.indexes == set()

    adapter.create_indexes()
    assert adapter.schema_objects().indexes == expected_indexes(engine)

    adapter.drop_indexes()
    assert adapter.schema_objects().indexes == set()

    adapter.drop_schema()
    assert adapter.schema_objects().structures == set()
