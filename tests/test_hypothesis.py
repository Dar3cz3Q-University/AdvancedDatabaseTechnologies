import json
import math
import re
import sqlite3
from datetime import timedelta

import polars as pl
import pytest
from test_runner import FakeAdapter
from typer.testing import CliRunner

from dbbench.engines import ADAPTERS
from dbbench.hypothesis import (
    ENGINES,
    QUERIES,
    RUNS,
    HypothesisQuery,
    Variant,
    parameter_sets,
    profile_statements,
    run_hypothesis,
)
from dbbench.main import app
from dbbench.model import Engine
from dbbench.results import digest, read_measurements, verify
from dbbench.scenarios.geo import EARTH_RADIUS_M

SEED = 7


@pytest.fixture(scope="module")
def positions(dataset_dir):
    return pl.read_csv(
        dataset_dir / "gps_positions.csv", columns=["id", "recorded_at", "latitude", "longitude"]
    ).rows(named=True)


@pytest.fixture(scope="module")
def sqlite(positions):
    """gps_positions in SQLite, behind the %(name)s parameters of the SQL drivers."""
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE gps_positions (id, recorded_at, latitude, longitude)")
    conn.executemany(
        "INSERT INTO gps_positions VALUES (:id, :recorded_at, :latitude, :longitude)", positions
    )

    class Cursor:
        def __init__(self):
            self.cur = conn.cursor()

        def execute(self, query, params):
            text = {k: f"{v:%Y-%m-%d %H:%M:%S}" if hasattr(v, "year") else v
                    for k, v in dict(params).items()}  # fmt: skip
            self.cur.execute(re.sub(r"%\((\w+)\)s", r":\1", query), text)

        def __getattr__(self, name):
            return getattr(self.cur, name)

    class Connection:
        cursor = staticmethod(Cursor)
        commit = staticmethod(conn.commit)

    return Connection()


def distance_m(row, p):
    a, b = math.radians(row["latitude"]), math.radians(p["latitude"])
    dlon = math.radians(row["longitude"] - p["longitude"])
    h = math.sin((a - b) / 2) ** 2 + math.cos(a) * math.cos(b) * math.sin(dlon / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(h))


def expected(query, positions, p):
    """The answer computed in Python, without SQL."""
    if query == "Q3":
        nearest = sorted((distance_m(r, p), r["id"]) for r in positions)[: p["limit"]]
        return [{"id": i, "distance_m": d} for d, i in nearest]
    hits = [r for r in positions if distance_m(r, p) <= p["radius_m"]]
    if query == "Q2":
        start, end = (f"{p[k]:%Y-%m-%d %H:%M:%S}" for k in ("start", "end"))
        hits = [r for r in hits if start <= r["recorded_at"] < end]
    return [
        {
            "positions": len(hits),
            "id_sum": sum(r["id"] for r in hits) if hits else None,
            "last_recorded_at": max((r["recorded_at"] for r in hits), default=None),
        }
    ]


@pytest.mark.parametrize("variant", [Variant.A, Variant.B])
@pytest.mark.parametrize("query", QUERIES)
def test_numeric_variants_return_the_right_rows(query, variant, sqlite, positions):
    q = HypothesisQuery(query, variant)
    for p in parameter_sets(query, SEED)[:4]:
        got = q.postgres(sqlite, p)
        assert digest(q.normalize(got)) == digest(q.normalize(expected(query, positions, p)))


def test_large_radius_covers_much_of_the_table_and_small_radius_little(positions):
    def share(query):
        sets = parameter_sets(query, SEED)[:5]
        hits = sum(distance_m(r, p) <= p["radius_m"] for p in sets for r in positions)
        return hits / len(positions) / len(sets)

    assert share("Q1S") < 0.01 < share("Q1M") < 0.1
    assert share("Q1L") > 0.4


def test_nearest_positions_are_inside_the_prefilter_box(positions):
    """B and MariaDB's C search only within radius_m: the N nearest must be closer."""
    for p in parameter_sets("Q3", SEED):
        assert sum(distance_m(r, p) <= p["radius_m"] for r in positions) >= p["limit"]


@pytest.mark.parametrize("query", QUERIES)
def test_parameter_sets_are_deterministic_and_enough_for_a_session(query):
    sets = parameter_sets(query, SEED)
    assert sets == parameter_sets(query, SEED)
    assert sets != parameter_sets(query, SEED + 1)
    assert len({p["id"] for p in sets}) == HypothesisQuery(query, Variant.A).pool_needed(RUNS)
    if query == "Q2":
        assert all(p["end"] - p["start"] == timedelta(days=7) for p in sets)


@pytest.mark.parametrize("engine", ENGINES)
def test_each_variant_has_only_its_own_index(engine):
    def indexes(variant):
        statements = profile_statements(ADAPTERS[engine].engine, variant)
        return [re.search(r"\bix_\w+", s).group() for s in statements]

    assert indexes(Variant.A) == []
    assert indexes(Variant.B) == ["ix_gps_positions_lat_lon"]
    assert indexes(Variant.C) == ["ix_gps_positions_location"]


class SchemaRecorder(FakeAdapter):
    """Records the index changes of a session; the queries are answered by the test."""

    def __init__(self, engine):
        super().__init__(engine)
        self.log = []
        self.handle = self

    def load(self, directory):
        self.log.append("load")
        return {"gps_positions": 0.5}

    def drop_indexes(self):
        self.log.append("drop indexes")

    def cursor(self):
        return self

    def execute(self, statement):
        self.log.append(re.search(r"\bix_\w+", statement).group())

    def close(self): ...
    def commit(self): ...


def test_session_loads_once_and_measures_every_variant(tmp_path, dataset_dir, monkeypatch):
    monkeypatch.setattr(HypothesisQuery, "postgres", lambda self, db, p: [{"distance_m": 1.0}])
    adapter = SchemaRecorder(Engine.POSTGRES)
    out = run_hypothesis(Engine.POSTGRES, dataset_dir.name, dataset_dir.parent, tmp_path,
                         adapter=adapter, log=lambda *_: None)  # fmt: skip
    assert out.name.endswith("_postgres_test_hypothesis")
    assert adapter.log == [
        "load",
        "drop indexes",
        "drop indexes",
        "ix_gps_positions_lat_lon",
        "drop indexes",
        "ix_gps_positions_location",
    ]
    calls = read_measurements(out)
    per_cell = {(m["scenario"], m["phase"]) for m in calls}
    assert per_cell == {(q, v) for q in QUERIES for v in Variant}
    assert len(calls) == len(per_cell) * RUNS * HypothesisQuery.iterations
    assert verify([out]).ok
    assert (out / "plans" / "Q3_C.json").exists()
    meta = json.loads((out / "meta.json").read_text())
    assert meta["finished_at"] and set(meta["phases"]) == set(Variant)


def test_cli_refuses_an_engine_without_the_variants():
    result = CliRunner().invoke(app, ["hypothesis", "mongo", "small"])
    assert result.exit_code == 2
    assert "postgres" in result.output and "mariadb" in result.output


@pytest.mark.integration
def test_all_variants_return_the_same_rows_on_a_database(adapter, dataset_dir, tmp_path):
    if adapter.engine not in ENGINES:
        pytest.skip("the hypothesis compares PostgreSQL and MariaDB")
    adapter.close()  # run_hypothesis connects it again
    out = run_hypothesis(adapter.engine, dataset_dir.name, dataset_dir.parent, tmp_path,
                         adapter=adapter, log=lambda *_: None)  # fmt: skip
    calls = read_measurements(out)
    assert all(m["status"] == "ok" for m in calls), [m for m in calls if m["status"] != "ok"]
    report = verify([out])
    assert set(report.compared) == set(QUERIES)
    assert report.ok, dict(report.mismatched)
