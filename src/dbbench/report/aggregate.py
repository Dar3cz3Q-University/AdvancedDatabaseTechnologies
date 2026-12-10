"""Aggregates of the raw measurements (architecture.md §6), one row per size, engine, phase and
scenario. Only calls with status ok are timed; the others are counted as `failed`."""

from pathlib import Path

import polars as pl

from dbbench.datagen.spec import SIZES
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


def sessions(results_dir: Path) -> list[Path]:
    """The newest session per engine and size in the directory (e.g. a matrix run)."""
    return [d for size in SIZES for d in latest_sessions(results_dir, size)]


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


def _ordered(table: pl.DataFrame) -> pl.DataFrame:
    """Sizes small → large, engines and phases as defined, scenarios in run order; adds titles."""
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
    titles = {s.id: s.title for s in registered}
    return table.sort(rank).with_columns(
        title=pl.col("scenario").replace_strict(titles, default="")
    )
