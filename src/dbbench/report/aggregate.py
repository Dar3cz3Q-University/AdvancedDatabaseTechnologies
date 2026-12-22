"""Aggregates of the raw measurements (architecture.md §6), one row per size, engine, phase and
scenario. Only calls with status ok are timed; the others are counted as `failed`."""

from itertools import product
from pathlib import Path

import polars as pl

from dbbench.datagen.spec import SIZES
from dbbench.hypothesis import QUERIES, Variant
from dbbench.model import Engine, Phase
from dbbench.results import latest_sessions, read_measurements
from dbbench.scenarios.registry import scenarios

KEYS = ["size", "engine", "phase", "scenario"]
SCHEMA = {
    "size": pl.String,
    "engine": pl.String,
    "phase": pl.String,
    "scenario": pl.String,
    "op": pl.String,
    "level": pl.String,
    "run": pl.Int64,
    "status": pl.String,
    "wall_ms": pl.Float64,
}


def sessions(results_dirs: list[Path]) -> list[Path]:
    """The newest session per engine and size across the directories (e.g. matrix runs)."""
    found = [d for r in results_dirs for size in SIZES for d in latest_sessions(r, size)]
    return _newest(found)


def scale_sessions(results_dirs: list[Path]) -> list[Path]:
    """The newest `bench scale` session per engine and size across the directories."""
    return _with_suffix(results_dirs, "scale")


def hypothesis_sessions(results_dirs: list[Path]) -> list[Path]:
    """The newest `bench hypothesis` session per engine and size across the directories."""
    return _with_suffix(results_dirs, "hypothesis")


def _with_suffix(results_dirs: list[Path], suffix: str) -> list[Path]:
    found = [
        d
        for r in results_dirs
        for d in r.glob(f"*_*_*_{suffix}")
        if (d / "measurements.jsonl").exists()
    ]
    return _newest(found)


def _newest(directories: list[Path]) -> list[Path]:
    """One session per engine and size: the newest (names start with a timestamp)."""
    latest: dict[tuple[str, str], Path] = {}
    for directory in sorted(directories, key=lambda d: d.name):
        _, engine, size = directory.name.split("_")[:3]
        latest[engine, size] = directory
    return list(latest.values())


def scale_summary(directories: list[Path]) -> pl.DataFrame:
    """Per size, engine, scenario and number of clients: throughput (measured calls that
    succeeded ÷ seconds from the common start to the last call's end) and latency."""
    keys = ["size", "engine", "scenario", "op", "level", "workers"]
    rows = [m for d in directories for m in read_measurements(d)]
    if not rows:
        return pl.DataFrame()
    calls = pl.DataFrame(
        [{k: m[k] for k in [*keys, "status", "start_ms", "wall_ms"]} for m in rows]
    )
    ok = pl.col("status") == "ok"
    table = calls.group_by(keys).agg(
        calls=ok.sum(),
        failed=(~ok).sum(),
        duration_s=(pl.col("start_ms") + pl.col("wall_ms")).max() / 1000,
        p50_ms=pl.col("wall_ms").filter(ok).quantile(0.5, "linear"),
        p95_ms=pl.col("wall_ms").filter(ok).quantile(0.95, "linear"),
    )
    table = table.with_columns(throughput_per_s=pl.col("calls") / pl.col("duration_s"))
    return _ordered(table).select(
        "size", "engine", "scenario", "op", "level", "title", "workers", "calls", "failed",
        "throughput_per_s", "p50_ms", "p95_ms",
    )  # fmt: skip


def measurements(directories: list[Path]) -> pl.DataFrame:
    rows = [{k: m.get(k) for k in SCHEMA} for d in directories for m in read_measurements(d)]
    return pl.DataFrame(rows, schema=SCHEMA)


def summary(calls: pl.DataFrame) -> pl.DataFrame:
    """mean_ms: average of the run means (requirement 12); run_min_ms / run_max_ms: the
    fastest and slowest run mean; p50_ms / p95_ms: over all measured calls."""
    ok = calls.filter(pl.col("status") == "ok")
    run_means = ok.group_by([*KEYS, "run"]).agg(pl.col("wall_ms").mean().alias("run_ms"))
    per_run = run_means.group_by(KEYS).agg(
        runs=pl.len(),
        mean_ms=pl.col("run_ms").mean(),
        run_min_ms=pl.col("run_ms").min(),
        run_max_ms=pl.col("run_ms").max(),
    )
    per_call = ok.group_by(KEYS).agg(
        calls=pl.len(),
        p50_ms=pl.col("wall_ms").quantile(0.5, "linear"),
        p95_ms=pl.col("wall_ms").quantile(0.95, "linear"),
    )
    failed = calls.filter(pl.col("status") != "ok").group_by(KEYS).agg(failed=pl.len())
    labels = calls.select([*KEYS, "op", "level"]).unique(KEYS)
    table = (
        labels.join(per_run, on=KEYS, how="left")
        .join(per_call, on=KEYS, how="left")
        .join(failed, on=KEYS, how="left")
        .with_columns(pl.col("runs", "calls", "failed").fill_null(0))
    )
    return _ordered(table).select(
        "size", "engine", "phase", "scenario", "op", "level", "title", "runs", "calls",
        "failed", "mean_ms", "run_min_ms", "run_max_ms", "p50_ms", "p95_ms",
    )  # fmt: skip


def index_effect(table: pl.DataFrame) -> pl.DataFrame:
    """Mean time before and after the test-phase indexes; speedup > 1: faster with them."""
    wide = table.pivot(
        on="phase", index=["size", "engine", "scenario", "op", "level"], values="mean_ms"
    )
    for phase in Phase:
        if phase not in wide.columns:
            wide = wide.with_columns(pl.lit(None, pl.Float64).alias(phase))
    wide = wide.rename({Phase.NO_INDEXES: "no_indexes_ms", Phase.INDEXES: "indexes_ms"})
    wide = wide.with_columns(speedup=pl.col("no_indexes_ms") / pl.col("indexes_ms"))
    return _ordered(wide).select(
        "size", "engine", "scenario", "op", "level", "title", "no_indexes_ms", "indexes_ms",
        "speedup",
    )  # fmt: skip


def hypothesis_table(directories: list[Path]) -> pl.DataFrame:
    """Per size, engine and query: mean time of variants A, B and C (the variant is the phase of
    the measurements); a_over_c, b_over_c > 1: the spatial index is faster."""
    if not directories:
        return pl.DataFrame()
    means = summary(measurements(directories)).rename({"scenario": "query"})
    cells = {(r["size"], r["engine"], r["query"], r["phase"]): r for r in means.to_dicts()}
    rows = []
    for size, engine, query in product(SIZES, Engine, QUERIES):
        by_variant = [cells.get((size, engine, query, v)) for v in Variant]
        if not any(by_variant):
            continue
        a, b, c = (r and r["mean_ms"] for r in by_variant)
        rows.append(
            {
                "size": size, "engine": engine, "query": query, "title": QUERIES[query],
                "a_ms": a, "b_ms": b, "c_ms": c,
                "a_over_c": a / c if a and c else None,
                "b_over_c": b / c if b and c else None,
                "failed": sum(r["failed"] for r in by_variant if r),
            }
        )  # fmt: skip
    numbers = ["a_ms", "b_ms", "c_ms", "a_over_c", "b_over_c"]
    return pl.DataFrame(rows, schema_overrides=dict.fromkeys(numbers, pl.Float64))


def hypothesis_verdict(table: pl.DataFrame) -> pl.DataFrame:
    """Acceptance criteria of business-analysis.md §6.4 per engine and query (Q1L is not
    judged). Empty: a size is missing or a variant has no successful call."""
    ratios = {(r["engine"], r["query"], r["size"]): r for r in table.to_dicts()}
    rows = []
    for engine, query in product(Engine, [q for q in QUERIES if q != "Q1L"]):
        by_size = [ratios.get((engine, query, s), {}) for s in ("small", "medium", "large")]
        if not any(by_size):
            continue
        rows.append(
            {"engine": engine, "query": query, "title": QUERIES[query]}
            | {f"a_over_c_{s}": r.get("a_over_c") for s, r in zip(SIZES, by_size, strict=True)}
            | {f"b_over_c_{s}": r.get("b_over_c") for s, r in zip(SIZES, by_size, strict=True)}
        )
    numbers = [f"{x}_over_c_{s}" for x in "ab" for s in SIZES]
    verdict = pl.DataFrame(rows, schema_overrides=dict.fromkeys(numbers, pl.Float64))
    a, b = (lambda s: pl.col(f"a_over_c_{s}")), (lambda s: pl.col(f"b_over_c_{s}"))
    return verdict.with_columns(
        ten_times_faster_than_a=(a("medium") >= 10) & (a("large") >= 10),
        faster_than_b=(b("medium") > 1) & (b("large") > 1),
        gain_grows=a("large") > a("small"),
    ).with_columns(
        confirmed=pl.col("ten_times_faster_than_a") & pl.col("faster_than_b") & pl.col("gain_grows")
    )


def _ordered(table: pl.DataFrame) -> pl.DataFrame:
    """Sizes small → large, engines and phases as defined, scenarios in run order, then the
    number of clients; adds titles."""
    registered = scenarios()
    orders = {
        "size": list(SIZES),
        "engine": list(Engine),
        "phase": list(Phase),
        "scenario": [s.id for s in registered],
    }
    keys = [k for k in orders if k in table.columns]
    rank = [
        pl.col(k).replace_strict(orders[k], list(range(len(orders[k]))), default=len(orders[k]))
        for k in keys
    ]
    if "workers" in table.columns:
        rank.append(pl.col("workers"))
    titles = {s.id: s.title for s in registered}
    return table.sort(rank).with_columns(
        title=pl.col("scenario").replace_strict(titles, default="")
    )
