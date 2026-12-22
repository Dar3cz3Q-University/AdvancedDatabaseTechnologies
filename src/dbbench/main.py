import time
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer

from dbbench.config import Settings
from dbbench.datagen.files import read_manifest
from dbbench.datagen.generator import generate as generate_dataset
from dbbench.datagen.spec import DEFAULT_SEED, SIZES
from dbbench.engines import get_adapter
from dbbench.engines.base import EngineAdapter
from dbbench.hypothesis import ENGINES as HYPOTHESIS_ENGINES
from dbbench.hypothesis import run_hypothesis
from dbbench.model import Engine, Phase
from dbbench.results import latest_sessions
from dbbench.results import verify as verify_sessions
from dbbench.runner import RunConfig, run_session
from dbbench.scale import DEFAULT_SCENARIOS as DEFAULT_SCALE
from dbbench.scale import ScaleConfig, run_scale
from dbbench.scenarios.registry import scenarios as registered_scenarios

app = typer.Typer(no_args_is_help=True, help="Database benchmark – see docs/test-app/.")


@app.callback()
def main() -> None:
    pass


@app.command()
def ping(
    engines: Annotated[
        list[Engine] | None, typer.Argument(help="Engines to check (default: all).")
    ] = None,
) -> None:
    """Connect to each engine and print its version and connection time."""
    settings = Settings()
    failed = False
    for engine in engines or list(Engine):
        start = time.perf_counter()
        try:
            with get_adapter(engine, settings) as adapter:
                version = adapter.server_version()
        except Exception as e:
            failed = True
            typer.secho(f"{engine:<9} FAIL  {type(e).__name__}: {e}", fg="red")
            continue
        elapsed_ms = (time.perf_counter() - start) * 1000
        typer.secho(f"{engine:<9} OK    {version}  ({elapsed_ms:.0f} ms)", fg="green")
    if failed:
        raise typer.Exit(1)


SizeName = StrEnum("SizeName", {name: name for name in SIZES})


@app.command()
def generate(
    sizes: Annotated[
        list[SizeName] | None, typer.Argument(help="Dataset sizes (default: all).")
    ] = None,
    seed: Annotated[int, typer.Option(help="Random seed.")] = DEFAULT_SEED,
    out: Annotated[Path, typer.Option(help="Output directory.")] = Path("data"),
) -> None:
    """Write the canonical dataset (CSV) and parameter pools to <out>/<size>/."""
    for size in sizes or list(SizeName):
        start = time.perf_counter()
        manifest = generate_dataset(SIZES[size], seed, out / size)
        elapsed_s = time.perf_counter() - start
        typer.echo(f"{size}: {out / size}  ({elapsed_s:.1f} s)")
        for table, n in manifest["counts"].items():
            typer.echo(f"  {table:<21} {n:>12,}")


EngineArg = Annotated[Engine, typer.Argument(help="Engine to work on.")]
DataOption = Annotated[Path, typer.Option(help="Directory with the generated datasets.")]


@app.command()
def seed(
    engine: EngineArg,
    size: Annotated[SizeName, typer.Argument(help="Dataset size (see bench generate).")],
    data: DataOption = Path("data"),
) -> None:
    """Recreate the schema (no test-phase indexes), bulk-load <data>/<size>/ and compare
    the row counts with its manifest."""
    directory = data / size
    expected = read_manifest(directory)["counts"]
    with get_adapter(engine, Settings()) as adapter:
        adapter.drop_schema()
        adapter.create_schema()
        times = adapter.load(directory)
        counts = adapter.counts()
    for step, seconds in times.items():
        typer.echo(f"  {step:<21} {seconds:>9.2f} s")
    typer.echo(f"load time: {sum(times.values()):.2f} s")
    wrong = {t: (counts.get(t), n) for t, n in expected.items() if counts.get(t) != n}
    if wrong:
        for table, (got, want) in wrong.items():
            typer.secho(f"  {table}: {got} rows, manifest says {want}", fg="red")
        raise typer.Exit(1)
    typer.secho(f"row counts match the manifest ({len(expected)} tables)", fg="green")


ResultsOption = Annotated[Path, typer.Option(help="Directory with the session results.")]


@app.command("list")
def list_scenarios() -> None:
    """Registered scenarios in run order (each has a method for every engine)."""
    scenarios = registered_scenarios()
    width = max(len(s.title) for s in scenarios)
    engines = " ".join(f"{e.value:<8}" for e in Engine)
    typer.echo(f"{'id':<4} {'op':<7} {'level':<9} {'title':<{width}} {engines}")
    for s in scenarios:
        marks = " ".join(f"{'✓':<8}" for _ in Engine)
        typer.echo(f"{s.id:<4} {s.op:<7} {s.level:<9} {s.title:<{width}} {marks}")


@app.command()
def run(
    engine: EngineArg,
    size: Annotated[SizeName, typer.Argument(help="Dataset size (see bench generate).")],
    scenario: Annotated[
        list[str] | None, typer.Option("--scenario", "-s", help="Scenario id (default: all).")
    ] = None,
    phase: Annotated[list[Phase] | None, typer.Option(help="Phase to run (default: both).")] = None,
    runs: Annotated[int, typer.Option(help="Measured runs per scenario.")] = 3,
    timeout: Annotated[float, typer.Option(help="Timeout per call in seconds.")] = 300,
    data: DataOption = Path("data"),
    results: ResultsOption = Path("results"),
) -> None:
    """Run a session: for each phase reload the data, then measure the scenarios."""
    config = RunConfig(runs=runs, timeout_s=timeout, phases=phase or list(Phase),
                       scenario_ids=scenario)  # fmt: skip
    out = run_session(engine, size, data, results, config, Settings(), log=typer.echo)
    typer.echo(f"results: {out}")


@app.command()
def verify(
    size: Annotated[SizeName, typer.Argument(help="Dataset size.")],
    session: Annotated[
        list[Path] | None,
        typer.Option(help="Session directories (default: the latest per engine)."),
    ] = None,
    results: ResultsOption = Path("results"),
) -> None:
    """Compare result digests of the same parameter sets across engines and phases."""
    directories = session or latest_sessions(results, size)
    if not directories:
        typer.secho(f"no sessions for {size} in {results}", fg="red")
        raise typer.Exit(1)
    report = verify_sessions(directories)
    typer.echo("sessions: " + ", ".join(report.sessions))
    for scenario, n in report.compared.items():
        wrong = report.mismatched.get(scenario, [])
        line = f"  {scenario:<4} {n:>5} parameter sets, {len(wrong)} different"
        if report.not_ok.get(scenario):
            line += f", {report.not_ok[scenario]} calls not ok (timeout / error)"
        typer.secho(line, fg="red" if wrong else "green")
        if wrong:
            typer.echo(f"       e.g. {', '.join(wrong[:5])}")
    if not report.ok:
        raise typer.Exit(1)


@app.command()
def scale(
    engine: EngineArg,
    size: Annotated[SizeName, typer.Argument(help="Dataset size (see bench generate).")],
    workers: Annotated[str, typer.Option(help="Numbers of concurrent clients.")] = "1,4,16",
    scenario: Annotated[
        list[str] | None,
        typer.Option(
            "--scenario", "-s", help=f"Scenario id (default: {', '.join(DEFAULT_SCALE)})."
        ),
    ] = None,
    calls: Annotated[int, typer.Option(help="Measured calls per client.")] = 25,
    warmup: Annotated[int, typer.Option(help="Warm-up calls per client.")] = 2,
    timeout: Annotated[float, typer.Option(help="Timeout per call in seconds.")] = 300,
    data: DataOption = Path("data"),
    results: ResultsOption = Path("results"),
) -> None:
    """Scalability test: N clients at once per scenario; throughput and latency per N."""
    config = ScaleConfig(
        workers=[int(n) for n in workers.split(",")],
        calls=calls,
        warmup=warmup,
        timeout_s=timeout,
        scenario_ids=scenario or list(DEFAULT_SCALE),
    )
    out = run_scale(engine, size, data, results, config, Settings(), log=typer.echo)
    typer.echo(f"results: {out}")


@app.command()
def hypothesis(
    engine: EngineArg,
    size: Annotated[SizeName, typer.Argument(help="Dataset size (see bench generate).")],
    timeout: Annotated[float, typer.Option(help="Timeout per call in seconds.")] = 300,
    data: DataOption = Path("data"),
    results: ResultsOption = Path("results"),
) -> None:
    """Hypothesis experiment: queries Q1–Q3 in variants A / B / C (postgres, mariadb)."""
    if engine not in HYPOTHESIS_ENGINES:
        raise typer.BadParameter(f"only for {', '.join(HYPOTHESIS_ENGINES)}")
    out = run_hypothesis(engine, size, data, results, timeout, Settings(), log=typer.echo)
    typer.echo(f"results: {out}")


@app.command()
def report(
    results: Annotated[
        list[Path], typer.Argument(help="Results directories, e.g. matrix runs (one per size).")
    ],
    out: Annotated[
        Path | None,
        typer.Option(help="Output directory (default: <results>/report; required for several)."),
    ] = None,
) -> None:
    """Aggregate the newest session per engine and size into CSV files and charts."""
    from dbbench.report import build_report  # matplotlib only for this command

    if out is None and len(results) > 1:
        raise typer.BadParameter("--out is required with several results directories")
    for path in build_report(results, out or results[0] / "report"):
        typer.echo(path)


schema_app = typer.Typer(no_args_is_help=True, help="Schema: tables, collections, constraints.")
indexes_app = typer.Typer(no_args_is_help=True, help="Test-phase indexes (ix_*).")
app.add_typer(schema_app, name="schema")
app.add_typer(indexes_app, name="indexes")


@schema_app.command("create")
def schema_create(engine: EngineArg) -> None:
    """Drop everything (data included) and create the schema without test-phase indexes."""
    with get_adapter(engine, Settings()) as adapter:
        adapter.drop_schema()
        adapter.create_schema()
        _print_objects(adapter)


@schema_app.command("drop")
def schema_drop(engine: EngineArg) -> None:
    """Drop all data and schema objects."""
    with get_adapter(engine, Settings()) as adapter:
        adapter.drop_schema()
        _print_objects(adapter)


@schema_app.command("show")
def schema_show(engine: EngineArg) -> None:
    """List tables / collections / constraints and test-phase indexes."""
    with get_adapter(engine, Settings()) as adapter:
        _print_objects(adapter)


@indexes_app.command("create")
def indexes_create(engine: EngineArg) -> None:
    """Create the test-phase indexes and print how long it took."""
    with get_adapter(engine, Settings()) as adapter:
        start = time.perf_counter()
        adapter.create_indexes()
        elapsed_s = time.perf_counter() - start
        _print_objects(adapter)
        typer.echo(f"index creation time: {elapsed_s:.2f} s")


@indexes_app.command("drop")
def indexes_drop(engine: EngineArg) -> None:
    """Drop the test-phase indexes."""
    with get_adapter(engine, Settings()) as adapter:
        adapter.drop_indexes()
        _print_objects(adapter)


def _print_objects(adapter: EngineAdapter) -> None:
    objects = adapter.schema_objects()
    for label, names in (("structures", objects.structures), ("indexes", objects.indexes)):
        typer.echo(f"{label} ({len(names)}): {', '.join(sorted(names)) or '-'}")
