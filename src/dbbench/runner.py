"""Runner (architecture.md §3.4): one session = one engine × one dataset size.

for phase in phases:
    drop schema → create schema → load → (indexes phase: create indexes)
    for scenario in run order:
        warm-up calls (not recorded; the last one captures the query plans),
        then runs × iterations measured calls
Every call takes the next unused parameter set from the scenario's pool, so calls never work
on the same records and no data has to be restored. The pools are reused from the start in
the next phase, on freshly loaded data, so both phases (and all engines) get the same calls.
"""

import json
import platform
import subprocess
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path

from dbbench.config import Settings
from dbbench.datagen.files import read_manifest
from dbbench.datagen.params import load_pool
from dbbench.engines import get_adapter
from dbbench.engines.base import EngineAdapter
from dbbench.model import Engine, Phase
from dbbench.results import MEASUREMENTS, ResultWriter, digest, write_meta
from dbbench.scenarios.base import Scenario
from dbbench.scenarios.registry import scenarios as registered_scenarios

ERROR_TEXT_MAX = 500
NOISE_SAMPLES = 3
PLANS = "plans"


@dataclass
class RunConfig:
    runs: int = 3
    timeout_s: float | None = 300
    phases: list[Phase] = field(default_factory=lambda: list(Phase))
    scenario_ids: list[str] | None = None  # None: all registered


@dataclass
class Call:
    status: str  # ok / timeout / error
    wall_ms: float | None = None
    rows: int | None = None
    digest: str | None = None
    server: dict[str, float] | None = None
    error: str | None = None


def run_session(
    engine: Engine,
    size: str,
    data_dir: Path,
    results_dir: Path,
    config: RunConfig,
    settings: Settings | None = None,
    adapter: EngineAdapter | None = None,
    log=print,
) -> Path:
    """Runs the session and returns its results directory."""
    dataset = data_dir / size
    manifest = read_manifest(dataset)
    scenarios = registered_scenarios(config.scenario_ids)
    pools = {s.id: load_pool(dataset / "params", s.id) for s in scenarios}
    for s in scenarios:  # fail before loading anything
        if len(pools[s.id]) < s.pool_needed(config.runs):
            raise ValueError(
                f"{s.id}: pool has {len(pools[s.id])} parameter sets, "
                f"{s.warmup} warm-up + {config.runs} runs × {s.iterations} need more"
            )

    session = f"{datetime.now(UTC):%Y%m%d-%H%M%S}_{engine}_{size}"
    out = results_dir / session
    (out / PLANS).mkdir(parents=True)
    adapter = adapter or get_adapter(engine, settings or Settings())
    meta = {
        "session": session,
        "engine": engine,
        "size": size,
        "dataset": {k: manifest[k] for k in ("seed", "end", "counts")},
        "config": {
            "runs": config.runs,
            "timeout_s": config.timeout_s,
            "phases": config.phases,
            "scenarios": {
                s.id: {"warmup": s.warmup, "iterations": s.iterations} for s in scenarios
            },
        },
        "git": _git(),
        "client": {"python": platform.python_version(), "machine": platform.machine()},
        "started_at": _now(),
        "phases": {},
    }
    write_meta(out, meta)

    with adapter, ResultWriter(out / MEASUREMENTS) as writer:
        meta["server_version"] = adapter.server_version()
        meta["server_settings"] = _optional(adapter, adapter.server_settings)
        for phase in config.phases:
            log(f"[{phase}] loading {dataset}")
            adapter.drop_schema()
            adapter.create_schema()
            load_s = adapter.load(dataset)
            phase_meta = {"load_s": load_s, "load_total_s": sum(load_s.values())}
            if phase == Phase.INDEXES:
                start = time.perf_counter()
                adapter.create_indexes()
                phase_meta["index_creation_s"] = time.perf_counter() - start
            phase_meta["storage"] = _optional(adapter, adapter.storage)
            noise = telemetry_noise(adapter)
            phase_meta["telemetry_noise"] = noise
            meta["phases"][phase] = phase_meta
            write_meta(out, meta)

            adapter.set_call_timeout(config.timeout_s)
            base = {"session": session, "engine": engine, "size": size, "phase": phase}
            for scenario in scenarios:
                log(f"[{phase}] {scenario.id} {scenario.title}")
                pool = iter(pools[scenario.id])
                _run_scenario(adapter, scenario, pool, config, base, writer, noise, out / PLANS)
            adapter.set_call_timeout(None)

    meta["finished_at"] = _now()
    write_meta(out, meta)
    return out


def _run_scenario(
    adapter: EngineAdapter,
    scenario: Scenario,
    pool: Iterator[dict],
    config: RunConfig,
    base: dict,
    writer: ResultWriter,
    noise: dict[str, float],
    plans_dir: Path,
) -> None:
    for i in range(1, scenario.warmup + 1):
        if i < scenario.warmup:
            call(adapter, scenario, next(pool), noise)
        else:
            plans_file = plans_dir / f"{scenario.id}_{base['phase']}.json"
            capture_plans(adapter, scenario, next(pool), base, plans_file)
    for run in range(1, config.runs + 1):
        timed_out = False
        for iteration in range(1, scenario.iterations + 1):
            params = next(pool)  # taken even when skipped: params_id ↔ (run, iteration) stays fixed
            if timed_out:
                continue
            result = call(adapter, scenario, params, noise)
            timed_out = result.status == "timeout"  # skip the rest of this run
            record = {
                **base,
                "scenario": scenario.id,
                "op": scenario.op,
                "level": scenario.level,
                "run": run,
                "iteration": iteration,
                "params_id": params["id"],
                "status": result.status,
                "wall_ms": result.wall_ms,
                "rows": result.rows,
                "digest": result.digest,
                "ts": _now(),
            }
            if result.server is not None:
                record["server"] = result.server
            if result.error:
                record["error"] = result.error
            writer.write(record)


def call(adapter: EngineAdapter, scenario: Scenario, params: dict, noise: dict[str, float]) -> Call:
    """One call: setup → snapshot → ⏱ engine method ⏱ → snapshot → check → digest.
    Only the method is timed; `server` is the snapshot difference minus `noise`."""
    p = scenario.setup({k: v for k, v in params.items() if k != "id"})
    method = getattr(scenario, adapter.engine.value)
    db = adapter.handle
    try:
        before = adapter.telemetry_snapshot()
        with adapter.call_scope():
            start = time.perf_counter_ns()
            result = method(db, p)
            elapsed = time.perf_counter_ns() - start
        after = adapter.telemetry_snapshot()
        checked = scenario.check(adapter.engine, db, p)
    except Exception as e:
        adapter.rollback()
        status = "timeout" if adapter.is_timeout(e) else "error"
        return Call(status, error=f"{type(e).__name__}: {e}"[:ERROR_TEXT_MAX])
    rows = len(result) if isinstance(result, list) else int(result)
    value = {"result": scenario.normalize(result), "check": checked}
    server = server_metrics(before, after, noise)
    return Call("ok", wall_ms=elapsed / 1e6, rows=rows, digest=digest(value), server=server)


def server_metrics(
    before: dict[str, float], after: dict[str, float], noise: dict[str, float] | None = None
) -> dict[str, float]:
    """after − before − noise per counter, never below 0; whole numbers as int."""
    noise = noise or {}
    metrics = {}
    for name, value in after.items():
        diff = round(max(value - before[name] - noise.get(name, 0), 0), 3)
        metrics[name] = int(diff) if float(diff).is_integer() else diff
    return metrics


def telemetry_noise(adapter: EngineAdapter) -> dict[str, float]:
    """What taking the two snapshots of a call adds by itself (their own statements, server
    background work): the smallest difference between back-to-back snapshots."""
    snapshots = [adapter.telemetry_snapshot() for _ in range(NOISE_SAMPLES + 1)]
    diffs = [server_metrics(a, b) for a, b in pairwise(snapshots)]
    return {name: min(d[name] for d in diffs) for name in diffs[0]}


def capture_plans(
    adapter: EngineAdapter, scenario: Scenario, params: dict, base: dict, path: Path
) -> None:
    """Run the call through a recording handle and write the plan of every statement it sent
    to plans/<scenario>_<phase>.json."""
    p = scenario.setup({k: v for k, v in params.items() if k != "id"})
    method = getattr(scenario, adapter.engine.value)
    plans = {
        "engine": base["engine"],
        "scenario": scenario.id,
        "phase": base["phase"],
        "params_id": params["id"],
    }
    try:
        with adapter.call_scope():
            plans["statements"] = adapter.capture_plans(lambda db: method(db, p))
    except Exception as e:
        adapter.rollback()
        plans["error"] = f"{type(e).__name__}: {e}"[:ERROR_TEXT_MAX]
    path.write_text(json.dumps(plans, indent=2, ensure_ascii=False, default=str) + "\n")


def _optional(adapter: EngineAdapter, read: Callable[[], dict]) -> dict:
    """Session metadata the engine may fail to report; the error is kept, the session goes on."""
    try:
        return read()
    except Exception as e:
        adapter.rollback()
        return {"error": f"{type(e).__name__}: {e}"[:ERROR_TEXT_MAX]}


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _git() -> dict:
    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args], capture_output=True, text=True, check=True
        ).stdout.strip()

    try:
        return {"commit": git("rev-parse", "HEAD"), "dirty": bool(git("status", "--porcelain"))}
    except (OSError, subprocess.CalledProcessError):
        return {"commit": None, "dirty": None}
