"""bench report: aggregate the sessions of a results directory into CSV files and charts."""

from pathlib import Path

from dbbench.report.aggregate import index_effect, measurements, sessions, summary
from dbbench.report.charts import write_charts


def build_report(results_dir: Path, out: Path) -> list[Path]:
    """Writes out/summary.csv, out/indexes.csv and out/charts/*.png; returns the files."""
    directories = sessions(results_dir)
    if not directories:
        raise ValueError(f"no sessions in {results_dir}")
    table = summary(measurements(directories))
    effect = index_effect(table)
    out.mkdir(parents=True, exist_ok=True)
    table.write_csv(out / "summary.csv")
    effect.write_csv(out / "indexes.csv")
    return [out / "summary.csv", out / "indexes.csv", *write_charts(table, effect, out / "charts")]
