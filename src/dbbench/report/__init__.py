"""bench report: aggregate the sessions of results directories into CSV files and charts."""

from pathlib import Path

from dbbench.report.aggregate import (
    hypothesis_sessions,
    hypothesis_table,
    hypothesis_verdict,
    index_effect,
    measurements,
    scale_sessions,
    scale_summary,
    sessions,
    summary,
)
from dbbench.report.charts import hypothesis_chart, write_charts


def build_report(results_dirs: list[Path], out: Path) -> list[Path]:
    """Writes out/summary.csv, out/indexes.csv, out/scale.csv (when there are `bench scale`
    sessions), out/hypothesis.csv and hypothesis_verdict.csv (with `bench hypothesis` sessions)
    and out/charts/*.png; returns the files."""
    directories = sessions(results_dirs)
    if not directories:
        raise ValueError(f"no sessions in {', '.join(map(str, results_dirs))}")
    table = summary(measurements(directories))
    effect = index_effect(table)
    scale = scale_summary(scale_sessions(results_dirs))
    out.mkdir(parents=True, exist_ok=True)
    table.write_csv(out / "summary.csv")
    effect.write_csv(out / "indexes.csv")
    files = [out / "summary.csv", out / "indexes.csv"]
    if not scale.is_empty():
        scale.write_csv(out / "scale.csv")
        files.append(out / "scale.csv")
    files += write_charts(table, effect, scale, out / "charts")
    hypothesis = hypothesis_table(hypothesis_sessions(results_dirs))
    if not hypothesis.is_empty():
        hypothesis.write_csv(out / "hypothesis.csv")
        hypothesis_verdict(hypothesis).write_csv(out / "hypothesis_verdict.csv")
        files += [out / "hypothesis.csv", out / "hypothesis_verdict.csv"]
        files.append(hypothesis_chart(hypothesis, out / "charts" / "hypothesis.png"))
    return files
