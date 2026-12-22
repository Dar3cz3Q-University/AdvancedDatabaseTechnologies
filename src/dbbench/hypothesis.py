"""Hypothesis experiment (`bench hypothesis`, build-plan step 11; business-analysis.md §6):
proximity queries Q1–Q3 on gps_positions in three variants, in PostgreSQL and MariaDB.

A – numeric latitude / longitude, haversine formula, no index;
B – as A, with a bounding-box prefilter and a B-tree index on (latitude, longitude);
C – spatial column with a spatial index.

One session = one engine × one dataset size. The data is loaded once; before each variant all
test-phase indexes are dropped and only the variant's own index is created. The variant is the
`phase` of the measurements, so `verify` checks that all variants return the same rows.

Every variant measures distance on the same sphere (see scenarios/geo.py). Q1 and Q2 return
the number of positions, the sum of their ids (shows that the rows are the same) and the last
recorded_at: at the large radius, transferring millions of rows would hide the cost of finding
them. recorded_at is in neither index, so no variant is answered from its index alone.
"""

import time
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path

from dbbench.config import Settings
from dbbench.datagen.files import read_manifest
from dbbench.datagen.spec import GPS_DAYS, gps_days, rng
from dbbench.datagen.world import CITIES
from dbbench.engines import get_adapter
from dbbench.engines.base import EngineAdapter, split_statements
from dbbench.model import Engine, Level, Op
from dbbench.results import MEASUREMENTS, ResultWriter, write_meta
from dbbench.runner import PLANS, RunConfig, _git, _now, _optional, _run_scenario, telemetry_noise
from dbbench.scenarios.base import Rows, Scenario, sql_rows
from dbbench.scenarios.geo import EARTH_RADIUS_M, bounding_box, bounds, wkt

ENGINES = [Engine.POSTGRES, Engine.MARIADB]
RUNS = 3


class Variant(StrEnum):
    A = "A"
    B = "B"
    C = "C"


PROFILES = {  # names in schema/<engine>/indexes.sql
    Variant.A: [],
    Variant.B: ["ix_gps_positions_lat_lon"],
    Variant.C: ["ix_gps_positions_location"],
}
QUERIES = {
    "Q1S": "Positions within 500 m",
    "Q1M": "Positions within 5 km",
    "Q1L": "Positions within 300 km",
    "Q2": "Positions within 5 km in 7 days",
    "Q3": "10 nearest positions",
}
# Q3: size of the prefilter box; the 10 nearest positions are always closer (tested)
RADIUS_M = {"Q1S": 500.0, "Q1M": 5_000.0, "Q1L": 300_000.0, "Q2": 5_000.0, "Q3": 5_000.0}
WINDOW_DAYS = 7
NEAREST = 10

# --- SQL ---------------------------------------------------------------------

HAVERSINE = f"""2 * {EARTH_RADIUS_M} * ASIN(SQRT(
        POWER(SIN(RADIANS(latitude - %(latitude)s) / 2), 2)
        + COS(RADIANS(%(latitude)s)) * COS(RADIANS(latitude))
        * POWER(SIN(RADIANS(longitude - %(longitude)s) / 2), 2)))"""
NUMERIC_BOX = """latitude BETWEEN %(south)s AND %(north)s
  AND longitude BETWEEN %(west)s AND %(east)s"""
POINT_POSTGRES = "ST_GeogFromText(%(wkt)s)"
SPHERE_MARIADB = f"ST_Distance_Sphere(location, ST_GeomFromText(%(wkt)s, 4326), {EARTH_RADIUS_M})"
BOX_MARIADB = "MBRContains(ST_GeomFromText(%(box)s, 4326), location)"

WITHIN = {  # Q1, Q2: positions within radius_m
    Variant.A: f"{HAVERSINE} <= %(radius_m)s",
    Variant.B: f"{NUMERIC_BOX}\n  AND {HAVERSINE} <= %(radius_m)s",
}
WITHIN_C = {
    Engine.POSTGRES: f"ST_DWithin(location, {POINT_POSTGRES}, %(radius_m)s, false)",
    Engine.MARIADB: f"{BOX_MARIADB}\n  AND {SPHERE_MARIADB} <= %(radius_m)s",
}
NEAREST_SQL = """
SELECT id, {distance} AS distance_m
FROM gps_positions
{where}
ORDER BY {order}, id
LIMIT %(limit)s
"""
NEAREST_AB = {
    Variant.A: NEAREST_SQL.format(distance=HAVERSINE, where="", order="distance_m"),
    Variant.B: NEAREST_SQL.format(
        distance=HAVERSINE, where=f"WHERE {NUMERIC_BOX}", order="distance_m"
    ),
}
NEAREST_C = {
    # KNN: <-> reads the GiST index in distance order, no radius needed
    Engine.POSTGRES: NEAREST_SQL.format(
        distance=f"ST_Distance(location, {POINT_POSTGRES}, false)",
        where="",
        order=f"location <-> {POINT_POSTGRES}",
    ),
    # MariaDB cannot order by distance from the index: bounding box, then sort
    Engine.MARIADB: NEAREST_SQL.format(
        distance=SPHERE_MARIADB, where=f"WHERE {BOX_MARIADB}", order="distance_m"
    ),
}


def query_sql(query: str, variant: Variant, engine: Engine) -> str:
    if query == "Q3":
        return NEAREST_C[engine] if variant == Variant.C else NEAREST_AB[variant]
    within = WITHIN_C[engine] if variant == Variant.C else WITHIN[variant]
    window = "\n  AND recorded_at >= %(start)s AND recorded_at < %(end)s" if query == "Q2" else ""
    return f"""
SELECT COUNT(*) AS positions, SUM(id) AS id_sum, MAX(recorded_at) AS last_recorded_at
FROM gps_positions
WHERE {within}{window}
"""


class HypothesisQuery(Scenario):
    """One query in one variant. Not in the scenario registry: these are not among the 24
    CRUD scenarios and exist only for the two SQL engines."""

    op = Op.READ
    level = Level.ADVANCED
    warmup = 2
    iterations = 5  # variant A scans the whole table on every call

    def __init__(self, query: str, variant: Variant) -> None:
        self.id = query
        self.title = QUERIES[query]
        self.variant = variant

    def postgres(self, db, p: dict) -> Rows:
        return sql_rows(db, query_sql(self.id, self.variant, Engine.POSTGRES), p)

    def mariadb(self, db, p: dict) -> Rows:
        return sql_rows(db, query_sql(self.id, self.variant, Engine.MARIADB), p)

    def normalize(self, result: object) -> object:
        """Distances to 0.1 m, as in R3."""
        if self.id != "Q3":
            return result
        return [{**row, "distance_m": round(row["distance_m"], 1)} for row in result]


# --- parameters and index profiles -------------------------------------------


def parameter_sets(query: str, seed: int) -> list[dict]:
    """Points around random city centres (as in R3); the same for every variant and engine.
    Computed from the dataset's seed, so the generated datasets do not need new files."""
    r = rng(seed, f"hypothesis-{query}")
    radius = RADIUS_M[query]
    rows = []
    for i in range(1, HypothesisQuery(query, Variant.A).pool_needed(RUNS) + 1):
        city = CITIES[r.integers(len(CITIES))]
        lat = round(float(city.lat + r.normal(0, 0.03)), 6)
        lon = round(float(city.lon + r.normal(0, 0.045)), 6)
        west, south, east, north = bounds(lon, lat, radius)
        p = {
            "id": f"{query}-{i:04d}",
            "latitude": lat, "longitude": lon, "wkt": wkt(lon, lat), "radius_m": radius,
            "west": west, "south": south, "east": east, "north": north,
            "box": bounding_box(lon, lat, radius),
        }  # fmt: skip
        if query == "Q2":
            first = gps_days()[r.integers(GPS_DAYS - WINDOW_DAYS + 1)]
            p["start"] = datetime.combine(first, datetime.min.time(), UTC)
            p["end"] = p["start"] + timedelta(days=WINDOW_DAYS)
        if query == "Q3":
            p["limit"] = NEAREST
        rows.append(p)
    return rows


def profile_statements(engine: Engine, variant: Variant) -> list[str]:
    """The variant's CREATE INDEX statements, taken from schema/<engine>/indexes.sql."""
    text = get_adapter(engine, Settings()).schema_file("indexes.sql").read_text()
    return [
        s for s in split_statements(text) if any(name in s.split() for name in PROFILES[variant])
    ]


def _use_profile(adapter: EngineAdapter, variant: Variant) -> None:
    adapter.drop_indexes()
    cur = adapter.handle.cursor()
    for statement in profile_statements(adapter.engine, variant):
        cur.execute(statement)
    cur.close()
    adapter.handle.commit()


# --- session -----------------------------------------------------------------


def run_hypothesis(
    engine: Engine,
    size: str,
    data_dir: Path,
    results_dir: Path,
    timeout_s: float | None = 300,
    settings: Settings | None = None,
    adapter: EngineAdapter | None = None,
    log=print,
) -> Path:
    """Runs the session and returns its results directory (<time>_<engine>_<size>_hypothesis)."""
    dataset = data_dir / size
    manifest = read_manifest(dataset)
    pools = {q: parameter_sets(q, manifest["seed"]) for q in QUERIES}
    config = RunConfig(runs=RUNS, timeout_s=timeout_s)

    session = f"{datetime.now(UTC):%Y%m%d-%H%M%S}_{engine}_{size}_hypothesis"
    out = results_dir / session
    (out / PLANS).mkdir(parents=True)
    adapter = adapter or get_adapter(engine, settings or Settings())
    meta = {
        "session": session,
        "engine": engine,
        "size": size,
        "dataset": {k: manifest[k] for k in ("seed", "end", "counts")},
        "config": {
            "runs": RUNS,
            "warmup": HypothesisQuery.warmup,
            "iterations": HypothesisQuery.iterations,
            "timeout_s": timeout_s,
            "radius_m": RADIUS_M,
        },
        "git": _git(),
        "started_at": _now(),
        "phases": {},
    }
    write_meta(out, meta)

    with adapter, ResultWriter(out / MEASUREMENTS) as writer:
        meta["server_version"] = adapter.server_version()
        meta["server_settings"] = _optional(adapter, adapter.server_settings)
        log(f"loading {dataset}")
        adapter.drop_schema()
        adapter.create_schema()
        meta["load_s"] = adapter.load(dataset)
        for variant in Variant:
            start = time.perf_counter()
            _use_profile(adapter, variant)
            index_creation_s = time.perf_counter() - start
            noise = telemetry_noise(adapter)
            meta["phases"][variant] = {
                "indexes": PROFILES[variant],
                "index_creation_s": index_creation_s,
                "storage": _optional(adapter, adapter.storage),
                "telemetry_noise": noise,
            }
            write_meta(out, meta)

            adapter.set_call_timeout(timeout_s)
            base = {"session": session, "engine": engine, "size": size, "phase": variant}
            for query, pool in pools.items():
                log(f"[{variant}] {query} {QUERIES[query]}")
                scenario = HypothesisQuery(query, variant)
                _run_scenario(
                    adapter, scenario, iter(pool), config, base, writer, noise, out / PLANS
                )
            adapter.set_call_timeout(None)

    meta["finished_at"] = _now()
    write_meta(out, meta)
    return out
