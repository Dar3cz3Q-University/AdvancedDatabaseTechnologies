import json

import polars as pl
import pytest

from dbbench.model import Engine, Phase
from dbbench.report import build_report
from dbbench.report.aggregate import index_effect, measurements, sessions, summary

# R1 on postgres: run means 2, 4, 6 ms without indexes (calls 1+3, 3+5, 5+7), half with them
TIMES = {
    Phase.NO_INDEXES: [[1, 3], [3, 5], [5, 7]],
    Phase.INDEXES: [[0.5, 1.5], [1.5, 2.5], [2.5, 3.5]],
}


def _session(root, name: str, engine: str, failed: int = 0, size: str = "small") -> None:
    directory = root / name
    directory.mkdir()
    lines = []
    for phase, runs in TIMES.items():
        for scenario, op, level in (("R1", "read", "easy"), ("C1", "create", "easy")):
            for run, times in enumerate(runs, start=1):
                for ms in times:
                    lines.append({"engine": engine, "size": size, "phase": phase,
                                  "scenario": scenario, "op": op, "level": level, "run": run,
                                  "status": "ok", "wall_ms": ms, "server": {"x": 1}})  # fmt: skip
    for _ in range(failed):
        lines.append({**lines[0], "status": "timeout", "wall_ms": None})
    (directory / "measurements.jsonl").write_text("".join(json.dumps(m) + "\n" for m in lines))


@pytest.fixture
def results(tmp_path):
    _session(tmp_path, "20260101-000000_postgres_small", "postgres")  # older: ignored
    _session(tmp_path, "20260102-000000_postgres_small", "postgres", failed=1)
    for i, engine in enumerate(["mariadb", "mongo", "neo4j"]):
        _session(tmp_path, f"20260102-00000{i}_{engine}_small", engine)
    (tmp_path / "20260103-000000_mongo_small.incomplete").mkdir()  # interrupted: ignored
    return tmp_path


def test_summary_averages_the_run_means(results):
    table = summary(measurements(sessions([results])))
    assert table.height == 4 * 2 * 2  # engines × phases × scenarios
    assert list(table["engine"].unique(maintain_order=True)) == list(Engine)
    row = table.filter(
        (pl.col("engine") == "postgres")
        & (pl.col("phase") == "no_indexes")
        & (pl.col("scenario") == "R1")
    ).row(0, named=True)
    assert row["title"] == "Track a shipment"
    assert (row["runs"], row["calls"], row["failed"]) == (3, 6, 1)
    assert (row["mean_ms"], row["run_min_ms"], row["run_max_ms"]) == (4, 2, 6)
    assert row["p50_ms"] == 4
    assert row["p95_ms"] == pytest.approx(6.5)  # linear: 5 + 0.75 × (7 − 5)


def test_index_effect_is_time_without_over_time_with(results):
    effect = index_effect(summary(measurements(sessions([results]))))
    assert effect.height == 4 * 2
    assert effect["speedup"].to_list() == pytest.approx([2.0] * 8)


def test_report_writes_csv_and_charts(results):
    files = build_report([results], results / "report")
    names = {f.name for f in files}
    assert {"summary.csv", "indexes.csv", "level_small.png", "indexes_small.png",
            "op_read_small.png"} <= names  # fmt: skip
    assert not any(n.startswith("size_") for n in names)  # one size only
    assert all(f.stat().st_size > 0 for f in files)


def test_report_over_several_directories(results, tmp_path_factory):
    medium = tmp_path_factory.mktemp("medium")
    for engine in Engine:
        _session(medium, f"20260104-000000_{engine}_medium", engine, size="medium")
    assert len(sessions([results, medium])) == 8
    files = {f.name for f in build_report([results, medium], medium / "report")}
    assert {"level_small.png", "level_medium.png", "size_read.png"} <= files


def _scale_session(root, name: str, engine: str) -> None:
    """2 clients: 2 calls each from the common start, the last one ends at 400 ms."""
    directory = root / name
    directory.mkdir()
    calls = [(1, 0, 100), (1, 100, 100), (2, 0, 150), (2, 150, 250)]
    lines = [{"engine": engine, "size": "small", "scenario": "R1", "op": "read", "level": "easy",
              "workers": 2, "worker": w, "status": "ok", "start_ms": s, "wall_ms": ms}
             for w, s, ms in calls]  # fmt: skip
    (directory / "measurements.jsonl").write_text("".join(json.dumps(m) + "\n" for m in lines))


def test_scale_report(results):
    from dbbench.report.aggregate import scale_sessions, scale_summary

    _scale_session(results, "20260101-000000_postgres_small_scale", "postgres")
    _scale_session(results, "20260102-000000_mariadb_small_scale", "mariadb")
    assert len(sessions([results])) == 4  # CRUD sessions only
    table = scale_summary(scale_sessions([results]))
    assert table["engine"].to_list() == ["postgres", "mariadb"]
    row = table.row(0, named=True)
    assert (row["workers"], row["calls"], row["failed"]) == (2, 4, 0)
    assert row["throughput_per_s"] == pytest.approx(4 / 0.4)
    files = {f.name for f in build_report([results], results / "report")}
    assert {"scale.csv", "scale_small.png"} <= files
