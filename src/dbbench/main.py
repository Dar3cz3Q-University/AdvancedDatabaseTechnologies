import time
from typing import Annotated

import typer

from dbbench.config import Settings
from dbbench.engines import get_adapter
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
