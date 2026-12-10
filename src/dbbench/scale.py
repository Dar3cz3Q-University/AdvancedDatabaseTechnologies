"""Scalability test (`bench scale`, build-plan step 12): N clients run one scenario at once.

One session = one engine × one dataset size, on freshly loaded data with the test-phase
indexes. For each scenario and each N: N client processes (each with its own connection; not
threads, so the Python GIL does not limit the clients) run their warm-up calls, wait for each
other, then run `calls` measured calls each. Throughput = measured calls ÷ the time from the
common start to the last call's end; latency = wall_ms of each call.

Reads repeat their CRUD pool from the start when it runs out. Writes need an unused parameter
set per call: params/scale/<scenario>.json (larger pools) when it exists, else the CRUD pool.
"""

import itertools
import multiprocessing as mp
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from dbbench.config import Settings
from dbbench.datagen.files import read_manifest
from dbbench.datagen.params import SCALE_DIR, load_pool
from dbbench.engines import get_adapter
from dbbench.model import Engine, Op
from dbbench.results import MEASUREMENTS, ResultWriter, write_meta
from dbbench.runner import ERROR_TEXT_MAX, _git, _now
from dbbench.scenarios.base import Scenario
from dbbench.scenarios.registry import scenarios as registered_scenarios

DEFAULT_SCENARIOS = ["R1", "R3", "R6", "C4", "U1"]  # point / geo / aggregate read, insert, update


@dataclass
class ScaleConfig:
    workers: list[int] = field(default_factory=lambda: [1, 4, 16])
    calls: int = 25  # measured calls per client
    warmup: int = 2  # calls per client before the common start
    timeout_s: float | None = 300
    scenario_ids: list[str] = field(default_factory=lambda: list(DEFAULT_SCENARIOS))


def pool_for(dataset: Path, scenario: Scenario, needed: int) -> list[dict]:
    """`needed` parameter sets: the scale pool or the CRUD pool; reads may repeat theirs."""
    scale = dataset / "params" / SCALE_DIR / f"{scenario.id}.json"
    pool = (
        load_pool(scale.parent, scenario.id)
        if scale.exists()
        else load_pool(dataset / "params", scenario.id)
    )
    if scenario.op == Op.READ:
        return list(itertools.islice(itertools.cycle(pool), needed))
    if len(pool) < needed:
        raise ValueError(
            f"{scenario.id}: pool has {len(pool)} parameter sets, the clients need {needed} "
            "(each write needs an unused one); run `bench generate` for params/scale/"
        )
    return pool[:needed]


def split(params: list[dict], workers: int, warmup: int, calls: int) -> list[tuple[list, list]]:
    """(warm-up, measured) parameter sets of each client; no set is used twice."""
    per = warmup + calls
    return [
        (params[w * per : w * per + warmup], params[w * per + warmup : (w + 1) * per])
        for w in range(workers)
    ]


def run_scale(
    engine: Engine,
    size: str,
    data_dir: Path,
    results_dir: Path,
    config: ScaleConfig,
    settings: Settings | None = None,
    log=print,
) -> Path:
    """Runs the session and returns its results directory (<time>_<engine>_<size>_scale)."""
    settings = settings or Settings()
    dataset = data_dir / size
    manifest = read_manifest(dataset)
    scenarios = registered_scenarios(config.scenario_ids)
    per_level = config.warmup + config.calls
    pools = {s.id: pool_for(dataset, s, sum(config.workers) * per_level) for s in scenarios}

    session = f"{datetime.now(UTC):%Y%m%d-%H%M%S}_{engine}_{size}_scale"
    out = results_dir / session
    out.mkdir(parents=True)
    meta = {
        "session": session,
        "engine": engine,
        "size": size,
        "dataset": {k: manifest[k] for k in ("seed", "end", "counts")},
        "config": {
            "workers": config.workers,
            "calls": config.calls,
            "warmup": config.warmup,
            "timeout_s": config.timeout_s,
            "scenarios": [s.id for s in scenarios],
        },
        "git": _git(),
        "client": {"cpus": mp.cpu_count()},
        "started_at": _now(),
    }
    write_meta(out, meta)

    with get_adapter(engine, settings) as adapter:
        meta["server_version"] = adapter.server_version()
        log(f"loading {dataset} (with indexes)")
        adapter.drop_schema()
        adapter.create_schema()
        meta["load_s"] = adapter.load(dataset)
        adapter.create_indexes()
    write_meta(out, meta)

    base = {"session": session, "engine": engine, "size": size}
    with ResultWriter(out / MEASUREMENTS) as writer:
        for scenario in scenarios:
            params = iter(pools[scenario.id])
            for n in config.workers:
                taken = list(itertools.islice(params, n * per_level))
                clients = split(taken, n, config.warmup, config.calls)
                results = _run_clients(engine, settings, scenario.id, clients, config.timeout_s)
                record = {**base, "scenario": scenario.id, "op": scenario.op,
                          "level": scenario.level, "workers": n}  # fmt: skip
                for worker, calls in enumerate(results, start=1):
                    for call in calls:
                        writer.write({**record, "worker": worker, **call})
                log(_line(scenario.id, n, results))

    meta["finished_at"] = _now()
    write_meta(out, meta)
    return out


def _run_clients(engine, settings, scenario_id, clients, timeout_s) -> list[list[dict]]:
    ctx = mp.get_context("spawn")  # a fresh interpreter: no inherited connections
    barrier = ctx.Barrier(len(clients))
    queue = ctx.Queue()
    processes = [
        ctx.Process(
            target=_client,
            args=(i, engine, settings, scenario_id, warm, measured, timeout_s, barrier, queue),
        )
        for i, (warm, measured) in enumerate(clients)
    ]
    for p in processes:
        p.start()
    results: list = [None] * len(clients)
    for _ in clients:  # read before join: a full queue would block the child
        i, calls, error = queue.get()
        if error:
            for p in processes:
                p.terminate()
            raise RuntimeError(f"{scenario_id}, client {i + 1}: {error}")
        results[i] = calls
    for p in processes:
        p.join()
    return results


def _client(i, engine, settings, scenario_id, warm, measured, timeout_s, barrier, queue) -> None:
    """One client process: connect, warm up, wait for the others, run the measured calls.
    Times are relative to this client's release from the barrier (the common start)."""
    try:
        scenario = registered_scenarios([scenario_id])[0]
        with get_adapter(engine, settings) as adapter:
            adapter.set_call_timeout(timeout_s)
            for params in warm:
                _call(adapter, scenario, params, 0)
            barrier.wait()
            start = time.perf_counter_ns()
            calls = [
                {"call": n, **_call(adapter, scenario, params, start)}
                for n, params in enumerate(measured, start=1)
            ]
        queue.put((i, calls, None))
    except Exception as e:
        barrier.abort()  # the others must not wait for this client
        queue.put((i, None, f"{type(e).__name__}: {e}"))


def _call(adapter, scenario: Scenario, params: dict, start_ns: int) -> dict:
    p = scenario.setup({k: v for k, v in params.items() if k != "id"})
    method = getattr(scenario, adapter.engine.value)
    began = time.perf_counter_ns()
    try:
        with adapter.call_scope():
            method(adapter.handle, p)
        status, error = "ok", None
    except Exception as e:
        adapter.rollback()
        status = "timeout" if adapter.is_timeout(e) else "error"
        error = f"{type(e).__name__}: {e}"[:ERROR_TEXT_MAX]
    ended = time.perf_counter_ns()
    call = {"params_id": params["id"], "status": status, "start_ms": (began - start_ns) / 1e6,
            "wall_ms": (ended - began) / 1e6}  # fmt: skip
    if error:
        call["error"] = error
    return call


def _line(scenario_id: str, n: int, results: list[list[dict]]) -> str:
    calls = [c for client in results for c in client]
    ok = sorted(c["wall_ms"] for c in calls if c["status"] == "ok")
    if not ok:
        return f"{scenario_id} × {n:>2}: all {len(calls)} calls failed"
    duration_s = max(c["start_ms"] + c["wall_ms"] for c in calls) / 1000
    p95 = ok[min(len(ok) - 1, int(0.95 * len(ok)))]
    failed = len(calls) - len(ok)
    return (f"{scenario_id} × {n:>2}: {len(ok) / duration_s:8.1f} calls/s, "
            f"p50 {ok[len(ok) // 2]:.2f} ms, p95 {p95:.2f} ms"
            + (f", {failed} failed" if failed else ""))  # fmt: skip
