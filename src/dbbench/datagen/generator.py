"""`bench generate`: writes data/<size>/ – one CSV per table, params/<scenario>.json,
params/scale/<scenario>.json (bench scale), manifest.json.

CSV format (the loaders rely on it): header row, comma separator, `"` quoting, UTF-8; an empty
unquoted field is NULL; timestamps `YYYY-MM-DD HH:MM:SS` in UTC; dates `YYYY-MM-DD`; JSON
columns as JSON text; `location` as WKT `POINT(longitude latitude)` (SRID 4326), next to the
numeric `latitude` / `longitude`. Column types: files.SCHEMA.
"""

import json
from pathlib import Path

from dbbench.datagen import params, tables
from dbbench.datagen.spec import END, Size, iso

CSV_OPTIONS = {"datetime_format": "%Y-%m-%d %H:%M:%S", "date_format": "%Y-%m-%d"}
GPS_TABLE = "gps_positions"


def generate(size: Size, seed: int, out_dir: Path) -> dict:
    ds = tables.build(size, seed)
    out_dir.mkdir(parents=True, exist_ok=True)
    counts = {}
    for name, frame in ds.tables.items():
        frame.write_csv(out_dir / f"{name}.csv", **CSV_OPTIONS)
        counts[name] = frame.height
    with open(out_dir / f"{GPS_TABLE}.csv", "w", encoding="utf-8") as f:
        counts[GPS_TABLE] = tables.write_gps(ds, f, **CSV_OPTIONS)

    pools = params.build_pools(ds, counts)
    params.write_pools(pools, out_dir / "params")
    scale_pools = params.build_scale_pools(ds, counts)
    params.write_pools(scale_pools, out_dir / "params" / params.SCALE_DIR)
    manifest = {
        "size": size.name,
        "seed": seed,
        "end": iso(int(END.timestamp())),
        "counts": counts,
        "pools": {scenario: len(rows) for scenario, rows in pools.items()},
        "scale_pools": {scenario: len(rows) for scenario, rows in scale_pools.items()},
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest
