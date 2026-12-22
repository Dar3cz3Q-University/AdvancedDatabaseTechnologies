"""Results of a session (architecture.md §6): results/<session>/meta.json, measurements.jsonl.

`canonical()` brings values from every driver to one form, `digest()` hashes it; `verify()`
compares the digests of the same parameter set across engines and phases.
"""

import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Self

from bson.decimal128 import Decimal128

MEASUREMENTS = "measurements.jsonl"
META = "meta.json"


def canonical(value):
    """Same value from every engine → same JSON value.

    Datetimes: UTC, millisecond precision (naive ones are UTC – MariaDB, MongoDB). Decimal,
    Decimal128 and float: float rounded to 6 places. Neo4j temporal types: their Python value.
    None in a dict is left out, as MongoDB documents leave out NULL fields."""
    if hasattr(value, "to_native"):  # neo4j.time.DateTime / Date
        value = value.to_native()
    if isinstance(value, dict):
        return {k: canonical(v) for k, v in value.items() if v is not None}
    if isinstance(value, list | tuple):
        return [canonical(v) for v in value]
    if isinstance(value, datetime):
        utc = value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
        return utc.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal128):
        value = value.to_decimal()
    if isinstance(value, bool | int | str) or value is None:
        return value
    if isinstance(value, float | Decimal):
        return round(float(value), 6)
    return str(value)


def digest(value) -> str:
    text = json.dumps(canonical(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


class ResultWriter:
    """Appends one JSON line per measured call; flushed after every line."""

    def __init__(self, path: Path) -> None:
        self.file = open(path, "a", encoding="utf-8")  # noqa: SIM115 – closed in __exit__

    def write(self, record: dict) -> None:
        self.file.write(json.dumps(record, ensure_ascii=False) + "\n")
        self.file.flush()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.file.close()


def write_meta(directory: Path, meta: dict) -> None:
    (directory / META).write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n")


def read_measurements(directory: Path) -> list[dict]:
    with open(directory / MEASUREMENTS, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def latest_sessions(results_dir: Path, size: str) -> list[Path]:
    """The newest session directory per engine for the size (names start with a timestamp)."""
    latest: dict[str, Path] = {}
    for directory in sorted(results_dir.glob(f"*_*_{size}")):
        if (directory / MEASUREMENTS).exists():
            latest[directory.name.split("_")[1]] = directory
    return list(latest.values())


@dataclass
class Verification:
    sessions: list[str]
    compared: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    mismatched: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))
    not_ok: dict[str, int] = field(default_factory=lambda: defaultdict(int))

    @property
    def ok(self) -> bool:
        return not self.mismatched


def verify(directories: list[Path]) -> Verification:
    """For every params_id: the digests of all successful calls (all engines, both phases)
    must be equal. Calls that timed out or failed are counted, not compared."""
    result = Verification(sessions=[d.name for d in directories])
    digests: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for directory in directories:
        for m in read_measurements(directory):
            if m["status"] != "ok":
                result.not_ok[m["scenario"]] += 1
                continue
            digests[m["scenario"]][m["params_id"]].add(m["digest"])
    for scenario, by_params in sorted(digests.items()):
        for params_id, values in sorted(by_params.items()):
            result.compared[scenario] += 1
            if len(values) > 1:
                result.mismatched[scenario].append(params_id)
    return result
