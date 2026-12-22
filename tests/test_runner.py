import json
import sqlite3
from contextlib import nullcontext

import pytest

from dbbench import runner
from dbbench.datagen.params import load_pool
from dbbench.engines.base import RecordingConnection
from dbbench.model import Engine, Level, Op, Phase
from dbbench.results import read_measurements, verify
from dbbench.runner import RunConfig, run_session, server_metrics
from dbbench.scenarios.base import bind, sql_in
from dbbench.scenarios.registry import scenarios


class FakeAdapter:
    """Stands in for an engine: no database, every step succeeds."""

    def __init__(self, engine: Engine):
        self.engine = engine
        self.handle = engine
        self.timeout = None
        self.snapshots = 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def server_version(self):
        return f"fake {self.engine}"

    def drop_schema(self): ...
    def create_schema(self): ...
    def create_indexes(self): ...
    def rollback(self): ...

    def load(self, directory):
        return {"customers": 0.5}

    def set_call_timeout(self, seconds):
        self.timeout = seconds

    def call_scope(self):
        return nullcontext()

    def is_timeout(self, error):
        return isinstance(error, TimeoutError)

    def telemetry_snapshot(self):
        self.snapshots += 1  # every snapshot adds 1: the noise the runner subtracts
        return {"snapshots": self.snapshots}

    def capture_plans(self, run):
        run(self.handle)
        return [{"statement": "fake", "params": None, "plan": {}}]

    def storage(self):
        return {"table_bytes": 1}

    def server_settings(self):
        raise RuntimeError("not available")


class FakeR1:
    """Uses R1's pool; returns the tracking number – the same in every engine."""

    id, op, level, title = "R1", Op.READ, Level.EASY, "fake"
    warmup, iterations = 10, 30

    def setup(self, p):
        return p

    def check(self, engine, db, p):
        return None

    def normalize(self, result):
        return result

    def pool_needed(self, runs):
        return self.warmup + runs * self.iterations

    def answer(self, db, p):
        return [{"tracking_number": p["tracking_number"]}]

    postgres = mariadb = mongo = neo4j = answer


def session(tmp_path, dataset_dir, monkeypatch, scenario, engine=Engine.POSTGRES, runs=2):
    monkeypatch.setattr(runner, "registered_scenarios", lambda ids: [scenario])
    config = RunConfig(runs=runs, timeout_s=10)
    return run_session(
        engine, dataset_dir.name, dataset_dir.parent, tmp_path, config,
        adapter=FakeAdapter(engine), log=lambda *_: None,
    )  # fmt: skip


def test_session_writes_meta_and_one_line_per_call(tmp_path, dataset_dir, monkeypatch):
    out = session(tmp_path, dataset_dir, monkeypatch, FakeR1())
    lines = read_measurements(out)
    assert len(lines) == 2 * 2 * 30  # phases × runs × iterations; warm-up not recorded
    assert all(m["status"] == "ok" and m["wall_ms"] >= 0 for m in lines)
    by_phase = {p: [m["params_id"] for m in lines if m["phase"] == p] for p in Phase}
    assert by_phase[Phase.NO_INDEXES] == by_phase[Phase.INDEXES]  # same calls in both phases
    assert len(set(by_phase[Phase.INDEXES])) == 60  # every call its own parameter set
    assert by_phase[Phase.INDEXES][0] == "R1-0011"  # the first 10 went to the warm-up
    assert all(m["server"] == {"snapshots": 0} for m in lines)  # snapshot noise subtracted

    meta = json.loads((out / "meta.json").read_text())
    assert meta["finished_at"] and meta["server_version"] == "fake postgres"
    assert meta["server_settings"] == {"error": "RuntimeError: not available"}
    assert "index_creation_s" in meta["phases"]["indexes"]
    assert "index_creation_s" not in meta["phases"]["no_indexes"]
    for phase in Phase:
        assert meta["phases"][phase]["storage"] == {"table_bytes": 1}
        assert meta["phases"][phase]["telemetry_noise"] == {"snapshots": 1}
        plans = json.loads((out / "plans" / f"R1_{phase}.json").read_text())
        assert plans["params_id"] == "R1-0010"  # the last warm-up call
        assert plans["statements"] == [{"statement": "fake", "params": None, "plan": {}}]


def test_server_metrics_subtract_noise_and_never_go_below_zero():
    before = {"blks_hit": 10, "exec_ms": 1.0}
    after = {"blks_hit": 15, "exec_ms": 1.25}
    assert server_metrics(before, after) == {"blks_hit": 5, "exec_ms": 0.25}
    assert server_metrics(before, after, {"blks_hit": 1, "exec_ms": 0.5}) == {
        "blks_hit": 4,
        "exec_ms": 0,
    }


def test_verify_compares_engines(tmp_path, dataset_dir, monkeypatch):
    a = session(tmp_path / "a", dataset_dir, monkeypatch, FakeR1(), Engine.POSTGRES, runs=1)
    b = session(tmp_path / "b", dataset_dir, monkeypatch, FakeR1(), Engine.MONGO, runs=1)
    assert verify([a, b]).ok

    class Different(FakeR1):
        def mongo(self, db, p):
            return [{"tracking_number": p["tracking_number"].lower()}]

    c = session(tmp_path / "c", dataset_dir, monkeypatch, Different(), Engine.MONGO, runs=1)
    report = verify([a, c])
    assert not report.ok
    assert len(report.mismatched["R1"]) == 30


def test_timeout_skips_the_rest_of_the_run(tmp_path, dataset_dir, monkeypatch):
    class Slow(FakeR1):
        def postgres(self, db, p):
            if p["tracking_number"] == self.slow:
                raise TimeoutError
            return super().postgres(db, p)

    pool = load_pool(dataset_dir / "params", "R1")
    scenario = Slow()
    scenario.slow = pool[10 + 4]["tracking_number"]  # run 1, iteration 5
    lines = read_measurements(session(tmp_path, dataset_dir, monkeypatch, scenario, runs=2))
    first = [m for m in lines if m["phase"] == Phase.NO_INDEXES]
    run1 = [m for m in first if m["run"] == 1]
    assert [m["status"] for m in run1] == ["ok"] * 4 + ["timeout"]
    run2 = [m for m in first if m["run"] == 2]
    assert len(run2) == 30 and run2[0]["params_id"] == "R1-0041"  # pool position kept


def test_recording_connection_records_what_a_scenario_sends():
    """sqlite3 has the same DB-API shape as psycopg / mariadb (named parameters differ)."""
    conn = RecordingConnection(sqlite3.connect(":memory:"))
    cur = conn.cursor()
    cur.execute("CREATE TABLE t (id INTEGER)")
    cur.execute("INSERT INTO t VALUES (:id)", {"id": 7})
    assert cur.rowcount == 1
    cur.execute("SELECT id FROM t WHERE id = :id", {"id": 7})
    assert [d[0] for d in cur.description] == ["id"] and cur.fetchall() == [(7,)]
    conn.commit()
    assert conn.statements[1:] == [
        ("INSERT INTO t VALUES (:id)", {"id": 7}),
        ("SELECT id FROM t WHERE id = :id", {"id": 7}),
    ]


def test_bind_passes_only_the_parameters_a_statement_uses():
    p = {"a": 1, "b": [1, 2], "c": {"x": 1}}
    assert bind("SELECT %(a)s, %(a)s", p) == {"a": 1}
    statuses = {"statuses": ["X", "Y"]}
    assert sql_in(statuses, "statuses") == "%(statuses_0)s, %(statuses_1)s"
    assert statuses["statuses_1"] == "Y"


# rows a call returns: exactly, or at least (reads, and writes whose size varies)
EXACT_ROWS = {"R5": 1, "C1": 1, "C2": 2, "C3": 10_000, "C4": 1, "U1": 2, "U3": 1, "U4": 2,
              "U5": 2, "D1": 1, "D4": 1, "D6": 1}  # fmt: skip
MIN_ROWS = {"R1": 1, "R2": 0, "R3": 0, "R4": 1, "R6": 1, "C5": 1, "C6": 25, "U2": 1, "U6": 1,
            "D2": 0, "D3": 0, "D5": 2}  # fmt: skip


@pytest.mark.integration
def test_every_scenario_on_a_database(adapter, dataset_dir, tmp_path):
    """All registered scenarios, one run: every call succeeds, both phases give the same
    digests, telemetry and plans are recorded."""
    config = RunConfig(runs=1)
    out = run_session(
        adapter.engine, dataset_dir.name, dataset_dir.parent, tmp_path, config,
        log=lambda *_: None,
    )  # fmt: skip
    lines = read_measurements(out)
    registered = {s.id: s for s in scenarios()}
    assert len(lines) == 2 * sum(s.iterations for s in registered.values())
    assert [m for m in lines if m["status"] != "ok"] == []
    for m in lines:
        if m["scenario"] in EXACT_ROWS:
            assert m["rows"] == EXACT_ROWS[m["scenario"]], m
        else:
            assert m["rows"] >= MIN_ROWS[m["scenario"]], m
    assert all("exec_ms" in m["server"] for m in lines)
    report = verify([out])  # the same calls in both phases must give the same results
    assert report.ok, dict(report.mismatched)

    meta = json.loads((out / "meta.json").read_text())
    assert "error" not in meta["server_settings"]
    for phase in Phase:
        storage = meta["phases"][phase]["storage"]
        assert "error" in storage or sum(storage.values()) > 0
        for scenario in registered:
            plans = json.loads((out / "plans" / f"{scenario}_{phase}.json").read_text())
            assert "error" not in plans and plans["statements"], plans
        r1 = json.loads((out / "plans" / f"R1_{phase}.json").read_text())
        assert all("plan" in s for s in r1["statements"]), r1["statements"]
