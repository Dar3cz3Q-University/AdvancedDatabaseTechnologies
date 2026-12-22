"""Charts of the aggregates (PNG): per operation, per level, per size, the index effect and
scalability.
Times span from tenths of a millisecond to seconds, so every time axis is logarithmic."""

import math
from pathlib import Path

import matplotlib

matplotlib.use("Agg")  # files only, no display
import matplotlib.pyplot as plt  # noqa: E402
import polars as pl  # noqa: E402

from dbbench.datagen.spec import SIZES  # noqa: E402
from dbbench.hypothesis import QUERIES, Variant  # noqa: E402
from dbbench.model import Engine, Level, Op, Phase  # noqa: E402

COLORS = {  # the same colour per engine in every chart
    Engine.POSTGRES: "#336791",
    Engine.MARIADB: "#c0765a",
    Engine.MONGO: "#4a9d4f",
    Engine.NEO4J: "#8e5bb5",
}
VARIANTS = {  # colour, marker, legend
    Variant.A: ("#257de0", "o", "A – no index"),
    Variant.B: ("#f47230", "s", "B – B-tree on latitude, longitude"),
    Variant.C: ("#00b894", "^", "C – spatial index"),
}
PHASE_TITLES = {Phase.NO_INDEXES: "without indexes", Phase.INDEXES: "with indexes"}


def write_charts(
    table: pl.DataFrame, effect: pl.DataFrame, scale: pl.DataFrame, out: Path
) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    sizes = [s for s in SIZES if s in set(table["size"])]
    files = []
    for size in sizes:
        rows = table.filter(pl.col("size") == size)
        for op in Op:
            files.append(_save(_by_scenario(rows, op, size), out / f"op_{op}_{size}.png"))
        files.append(_save(_by_level(rows, size), out / f"level_{size}.png"))
        index_rows = effect.filter(pl.col("size") == size)
        files.append(_save(_index_effect(index_rows, size), out / f"indexes_{size}.png"))
    if len(sizes) > 1:  # one size is a single point per line
        for op in Op:
            files.append(_save(_by_size(table, op, sizes), out / f"size_{op}.png"))
    for size in [s for s in SIZES if not scale.is_empty() and s in set(scale["size"])]:
        rows = scale.filter(pl.col("size") == size)
        files.append(_save(_scaling(rows, size), out / f"scale_{size}.png"))
    return files


def hypothesis_chart(table: pl.DataFrame, path: Path) -> Path:
    """Mean time of variants A / B / C against the number of GPS positions, one panel per
    engine (rows) and query (columns)."""
    engines = [e for e in Engine if e in set(table["engine"])]
    sizes = [s for s in SIZES if s in set(table["size"])]
    positions = [SIZES[s].gps_positions for s in sizes]
    fig, axes = plt.subplots(len(engines), len(QUERIES), sharex=True, sharey=True, squeeze=False,
                             figsize=(3 * len(QUERIES), 0.8 + 2.9 * len(engines)))  # fmt: skip
    for row, engine in enumerate(engines):
        for ax, (query, title) in zip(axes[row], QUERIES.items(), strict=True):
            cells = table.filter((pl.col("engine") == engine) & (pl.col("query") == query))
            for variant, (color, marker, label) in VARIANTS.items():
                values = dict(zip(cells["size"], cells[f"{variant.lower()}_ms"], strict=True))
                ax.plot(positions, [values.get(s) for s in sizes], color=color, marker=marker,
                        linewidth=2, markersize=7, label=label)  # fmt: skip
            ax.set_xscale("log")
            ax.set_yscale("log")
            ax.set_xticks(positions, [f"{n / 1e6:g}M" for n in positions])
            ax.minorticks_off()
            ax.margins(x=0.15)
            ax.grid(which="major", alpha=0.3)
            if row == 0:
                ax.set_title(f"{query}: {title}", fontsize="medium")
            if row == len(engines) - 1:
                ax.set_xlabel("GPS positions")
        axes[row][0].set_ylabel(f"{engine}\nmean time [ms], log scale")
    fig.legend(*axes[0][0].get_legend_handles_labels(), loc="outside lower center", ncols=3,
               frameon=False)  # fmt: skip
    fig.suptitle("Hypothesis: proximity queries by index variant and dataset size")
    fig.set_layout_engine("constrained")
    fig.savefig(path, dpi=150)
    plt.close(fig)
    return path


def _scaling(rows: pl.DataFrame, size: str):
    """Per scenario: throughput (top) and p95 latency (bottom) against the number of clients."""
    ids = list(dict.fromkeys(rows["scenario"]))
    fig, axes = plt.subplots(2, len(ids), figsize=(3.2 * len(ids), 6), squeeze=False)
    for col, scenario in enumerate(ids):
        for row, (metric, label) in enumerate(
            [("throughput_per_s", "calls per second"), ("p95_ms", "p95 latency [ms]")]
        ):
            ax = axes[row][col]
            for engine in Engine:
                line = rows.filter((pl.col("scenario") == scenario) & (pl.col("engine") == engine))
                ax.plot(line["workers"], line[metric], marker="o", label=engine,
                        color=COLORS[engine])  # fmt: skip
            workers = sorted(set(rows["workers"]))
            ax.set_xscale("log", base=2)
            ax.set_xticks(workers, [str(w) for w in workers])
            ax.set_yscale("log")
            ax.grid(which="major", alpha=0.3)
            if row == 0:
                ax.set_title(scenario)
            else:
                ax.set_xlabel("concurrent clients")
            if col == 0:
                ax.set_ylabel(f"{label}, log scale")
    axes[0][-1].legend(frameon=False, fontsize="small")
    fig.suptitle(f"Scalability – {size} dataset")
    return fig


def _by_scenario(rows: pl.DataFrame, op: Op, size: str):
    """Mean time per scenario of the operation; whiskers: fastest and slowest run mean."""
    rows = rows.filter(pl.col("op") == op)
    ids = list(dict.fromkeys(rows["scenario"]))
    fig, axes = plt.subplots(1, len(Phase), figsize=(12, 4.5), sharey=True)
    for ax, phase in zip(axes, Phase, strict=True):
        _grouped_bars(ax, rows.filter(pl.col("phase") == phase), ids, "scenario", whiskers=True)
        ax.set_title(PHASE_TITLES[phase])
    axes[0].set_ylabel("mean time per call [ms], log scale")
    fig.suptitle(f"{op.capitalize()} scenarios – {size} dataset")
    return fig


def _by_level(rows: pl.DataFrame, size: str):
    """Geometric mean of the scenario means per level (scenarios differ by orders of
    magnitude, so an arithmetic mean would show only the slowest one)."""
    levels = [str(level) for level in Level]
    fig, axes = plt.subplots(1, len(Phase), figsize=(10, 4.5), sharey=True)
    for ax, phase in zip(axes, Phase, strict=True):
        geo = _geomean(rows.filter(pl.col("phase") == phase), "level")
        _grouped_bars(ax, geo, levels, "level")
        ax.set_title(PHASE_TITLES[phase])
    axes[0].set_ylabel("geometric mean of scenario means [ms], log scale")
    fig.suptitle(f"Scenarios by level – {size} dataset")
    return fig


def _by_size(table: pl.DataFrame, op: Op, sizes: list[str]):
    """Geometric mean of the operation's scenario means per dataset size."""
    rows = table.filter(pl.col("op") == op)
    fig, axes = plt.subplots(1, len(Phase), figsize=(10, 4.5), sharey=True)
    for ax, phase in zip(axes, Phase, strict=True):
        geo = _geomean(rows.filter(pl.col("phase") == phase), "size")
        for engine in Engine:
            line = geo.filter(pl.col("engine") == engine)
            values = dict(zip(line["size"], line["mean_ms"], strict=True))
            ax.plot(sizes, [values.get(s) for s in sizes], marker="o", label=engine,
                    color=COLORS[engine])  # fmt: skip
        ax.set_yscale("log")
        ax.set_title(PHASE_TITLES[phase])
        ax.grid(axis="y", which="major", alpha=0.3)
    axes[0].set_ylabel("geometric mean of scenario means [ms], log scale")
    axes[-1].legend(frameon=False)
    fig.suptitle(f"{op.capitalize()} scenarios by dataset size")
    return fig


def _index_effect(rows: pl.DataFrame, size: str):
    """Speedup with indexes per scenario: above 1 faster, below 1 slower."""
    ids = list(dict.fromkeys(rows["scenario"]))
    fig, ax = plt.subplots(figsize=(16, 4.5))
    _grouped_bars(ax, rows.rename({"speedup": "mean_ms"}), ids, "scenario", bottom=1)
    ax.axhline(1, color="black", linewidth=0.8)
    ax.set_ylabel("time without ÷ time with indexes, log scale")
    fig.suptitle(f"Effect of the test-phase indexes – {size} dataset")
    return fig


def _grouped_bars(ax, rows: pl.DataFrame, groups: list[str], column: str,
                  whiskers: bool = False, bottom: float | None = None) -> None:  # fmt: skip
    """One group per value of `column`, one bar per engine (value: mean_ms)."""
    width = 0.8 / len(Engine)
    for i, engine in enumerate(Engine):
        data = {r[column]: r for r in rows.filter(pl.col("engine") == engine).iter_rows(named=True)}
        xs = [g + (i - (len(Engine) - 1) / 2) * width for g in range(len(groups))]
        values = [_value(data.get(g)) for g in groups]
        kwargs = {}
        if whiskers:
            kwargs["yerr"] = [
                [_gap(data.get(g), "run_min_ms", below=True) for g in groups],
                [_gap(data.get(g), "run_max_ms", below=False) for g in groups],
            ]
        if bottom is not None:  # bars grow up or down from the reference line
            values = [v - bottom if not math.isnan(v) else v for v in values]
            kwargs["bottom"] = bottom
        ax.bar(xs, values, width, label=engine, color=COLORS[engine], **kwargs)
    ax.set_yscale("log")
    ax.set_xticks(range(len(groups)), groups)
    ax.grid(axis="y", which="major", alpha=0.3)
    ax.legend(frameon=False, fontsize="small")


def _value(row: dict | None) -> float:
    value = row and row.get("mean_ms")
    return float(value) if value else math.nan


def _gap(row: dict | None, key: str, below: bool) -> float:
    if not row or row.get(key) is None or not row.get("mean_ms"):
        return 0.0
    return row["mean_ms"] - row[key] if below else row[key] - row["mean_ms"]


def _geomean(rows: pl.DataFrame, by: str) -> pl.DataFrame:
    return (
        rows.filter(pl.col("mean_ms") > 0)
        .group_by(["engine", by])
        .agg(mean_ms=pl.col("mean_ms").log().mean().exp())
    )


def _save(fig, path: Path) -> Path:
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)
    return path
