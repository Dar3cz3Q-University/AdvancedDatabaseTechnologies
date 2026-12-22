import json

import polars as pl
import pytest

from dbbench.model import Engine, Phase
from dbbench.report import build_report
from dbbench.report.aggregate import (
    hypothesis_sessions,
    hypothesis_table,
    hypothesis_verdict,
    index_effect,
    measurements,
    sessions,
    summary,
)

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


def _hypothesis_session(root, engine: str, size: str, times: dict[str, tuple]) -> None:
    """times: query → mean ms of variants A, B, C (None: every call timed out)."""
    directory = root / f"20260102-000000_{engine}_{size}_hypothesis"
    directory.mkdir()
    lines = [{"engine": engine, "size": size, "phase": variant, "scenario": query, "op": "read",
              "level": "advanced", "run": run, "status": "ok" if ms else "timeout", "wall_ms": ms}
             for query, by_variant in times.items()
             for variant, ms in zip("ABC", by_variant, strict=True)
             for run in (1, 2, 3)]  # fmt: skip
    (directory / "measurements.jsonl").write_text("".join(json.dumps(m) + "\n" for m in lines))


def _hypothesis_results(root, engine: str = "postgres") -> None:
    by_size = {  # Q1S meets every criterion, the others miss one each; Q1L is not judged
        "small": {"Q1S": (50, 9, 5), "Q1M": (50, 9, 5), "Q1L": (9, 9, 9), "Q2": (900, 9, 1),
                  "Q3": (50, 9, 5)},
        "medium": {"Q1S": (100, 9, 5), "Q1M": (100, 4, 5), "Q1L": (9, 9, 9), "Q2": (100, 9, 5),
                   "Q3": (45, 9, 5)},
        "large": {"Q1S": (1000, 9, 5), "Q1M": (1000, 9, 5), "Q1L": (9, 9, 9), "Q2": (1000, 9, 5),
                  "Q3": (1000, 9, 5)},
    }  # fmt: skip
    for size, times in by_size.items():
        _hypothesis_session(root, engine, size, times)


def test_hypothesis_table_compares_the_variants(tmp_path):
    _hypothesis_results(tmp_path, "mariadb")
    _hypothesis_results(tmp_path, "postgres")
    table = hypothesis_table(hypothesis_sessions([tmp_path]))
    assert table.height == 3 * 2 * 5  # sizes × engines × queries
    row = table.row(0, named=True)
    assert (row["size"], row["engine"], row["query"]) == ("small", "postgres", "Q1S")
    assert (row["a_ms"], row["b_ms"], row["c_ms"]) == (50, 9, 5)
    assert (row["a_over_c"], row["b_over_c"], row["failed"]) == (10, 1.8, 0)


def test_hypothesis_verdict_applies_every_criterion(tmp_path):
    _hypothesis_results(tmp_path)
    verdict = hypothesis_verdict(hypothesis_table(hypothesis_sessions([tmp_path])))
    rows = {r["query"]: r for r in verdict.iter_rows(named=True)}
    checks = {
        q: (r["ten_times_faster_than_a"], r["faster_than_b"], r["gain_grows"], r["confirmed"])
        for q, r in rows.items()
    }
    assert checks == {
        "Q1S": (True, True, True, True),
        "Q1M": (True, False, True, False),  # B is faster at medium
        "Q2": (True, True, False, False),  # 900× at small, 200× at large
        "Q3": (False, True, True, False),  # 9× at medium
    }


def test_hypothesis_verdict_is_open_without_every_size_or_after_timeouts(tmp_path):
    _hypothesis_session(tmp_path, "postgres", "small", {"Q3": (50, 9, 5)})
    _hypothesis_session(tmp_path, "postgres", "medium", {"Q3": (100, 9, 5)})
    table = hypothesis_table(hypothesis_sessions([tmp_path]))
    assert hypothesis_verdict(table)["confirmed"].to_list() == [None]
    _hypothesis_session(tmp_path, "postgres", "large", {"Q3": (None, 9, 5)})
    table = hypothesis_table(hypothesis_sessions([tmp_path]))
    assert table["failed"].to_list() == [0, 0, 3]
    assert hypothesis_verdict(table)["confirmed"].to_list() == [None]


def test_report_includes_the_hypothesis(results):
    names = {"hypothesis.csv", "hypothesis_verdict.csv", "hypothesis.png"}
    assert not names & {f.name for f in build_report([results], results / "report")}
    _hypothesis_results(results)
    assert len(sessions([results])) == 4  # CRUD sessions only
    files = build_report([results], results / "report")
    assert names <= {f.name for f in files}
    assert all(f.stat().st_size > 0 for f in files)
