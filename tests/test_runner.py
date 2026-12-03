import json
from contextlib import nullcontext

import pytest

from dbbench import runner
from dbbench.datagen.params import load_pool
from dbbench.model import Engine, Level, Op, Phase
from dbbench.results import read_measurements, verify
from dbbench.runner import RunConfig, run_session


class FakeAdapter:
    """Stands in for an engine: no database, every step succeeds."""

    def __init__(self, engine: Engine):
        self.engine = engine
        self.handle = engine
        self.timeout = None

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

    meta = json.loads((out / "meta.json").read_text())
    assert meta["finished_at"] and meta["server_version"] == "fake postgres"
    assert "index_creation_s" in meta["phases"]["indexes"]
    assert "index_creation_s" not in meta["phases"]["no_indexes"]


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


@pytest.mark.integration
def test_pilot_scenarios_on_a_database(adapter, dataset_dir, tmp_path):
    config = RunConfig(runs=1, scenario_ids=["R1", "C1"])
    out = run_session(
        adapter.engine, dataset_dir.name, dataset_dir.parent, tmp_path, config,
        log=lambda *_: None,
    )  # fmt: skip
    lines = read_measurements(out)
    assert len(lines) == 2 * 2 * 30
    assert [m for m in lines if m["status"] != "ok"] == []
    assert {m["rows"] for m in lines if m["scenario"] == "C1"} == {1}
    assert all(m["rows"] >= 1 for m in lines if m["scenario"] == "R1")
