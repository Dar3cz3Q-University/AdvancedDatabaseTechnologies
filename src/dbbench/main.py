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
from dbbench.model import Engine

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
