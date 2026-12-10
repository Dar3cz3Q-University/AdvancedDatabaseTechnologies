"""Parameter pools: data/<size>/params/<scenario>.json, one parameter set per measured call.

Values use the SQL column names; times are ISO 8601 UTC. Scenarios that change data get records
prepared only for them (Dataset.reserved) and fresh ids for the records they insert, so the
calls do not interfere and every engine inserts rows with the same ids.
"""

import json
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import polars as pl

from dbbench.datagen import world
from dbbench.datagen.spec import (
    DAY_S,
    END_TS,
    GPS_DAYS,
    HISTORY_START_TS,
    PLANNED_DAYS,
    ROUTE_START_S,
    TODAY,
    day_ts,
    gps_days,
    iso,
    pool_size,
    rng,
)
from dbbench.datagen.tables import (
    COLLECTED,
    DROPPED_OFF,
    IN_HUB,
    OUT_FOR_DELIVERY,
    SIZE_CLASSES,
    STATUSES,
    TARIFF_PRICES,
    Dataset,
    emails,
    gps_frame,
    phones,
    tracking_numbers,
    vehicle_positions,
)
from dbbench.datagen.world import CITIES

NOW_TS = END_TS + 3600  # writes happen after the dataset's END; call i at NOW_TS + i minutes
C3_VEHICLES, C3_POINTS, C3_INTERVAL_S = 50, 200, 30
C5_MAX_STOPS = 30
C6_MAX_COMPARTMENTS = 40
EVENT_BLOCK = 1000  # event ids reserved per U2 / U6 call (a route or locker has fewer shipments)
D3_SLICE_DAYS = 10
STATUS_FILTERS = [  # R2: "in transit", "waiting / delivered", "problems"
    ["COLLECTED", "DROPPED_OFF", "IN_HUB", "OUT_FOR_DELIVERY"],
    ["PICKED_UP", "READY_FOR_PICKUP"],
    ["CANCELLED", "EXPIRED", "RETURNED"],
]


class Ids:
    """Fresh ids, after the last id of each table, handed out in scenario order."""

    def __init__(self, counts: dict[str, int]):
        self.next = {table: n + 1 for table, n in counts.items()}

    def take(self, table: str, n: int = 1) -> int:
        first = self.next[table]
        self.next[table] += n
        return first


def build_pools(ds: Dataset, counts: dict[str, int]) -> dict[str, list[dict]]:
    ids = Ids(counts)
    ctx = _Context(ds)
    pools = {}
    for scenario, builder in BUILDERS.items():
        r = rng(ds.seed, f"params-{scenario}")
        rows = builder(ctx, r, ids, pool_size(scenario))
        assert len(rows) == pool_size(scenario), scenario
        pools[scenario] = [{"id": f"{scenario}-{i:04d}", **p} for i, p in enumerate(rows, start=1)]
    return pools


SCALE_DIR = "scale"  # params/scale/: pools of bench scale
SCALE_C4_POOL = 1_000


def build_scale_pools(ds: Dataset, counts: dict[str, int]) -> dict[str, list[dict]]:
    """Pools of the write scenarios for `bench scale` (params/scale/): it runs N clients at
    once and needs more parameter sets than the CRUD pools. It is a session of its own on
    freshly loaded data, so these ids may repeat the ones of the CRUD pools."""
    ids = Ids(counts)
    ctx = _Context(ds)
    builders = {
        "C4": lambda r: _c4(ctx, r, ids, SCALE_C4_POOL),
        "U1": lambda r: _u1_scale(ctx, r, ids),
    }
    return {
        scenario: [
            {"id": f"{scenario}-S{i:04d}", **p}
            for i, p in enumerate(build(rng(ds.seed, f"scale-{scenario}")), start=1)
        ]
        for scenario, build in builders.items()
    }


def write_pools(pools: dict[str, list[dict]], directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for scenario, rows in pools.items():
        lines = ",\n".join(json.dumps(p, ensure_ascii=False, default=_plain) for p in rows)
        (directory / f"{scenario}.json").write_text(f"[\n{lines}\n]\n")


def load_pool(directory: Path, scenario: str) -> list[dict]:
    return json.loads((directory / f"{scenario}.json").read_text())


def expand_gps_batch(p: dict) -> list[dict]:
    """The rows of one C3 batch (generated, not stored: 10,000 rows per parameter set)."""
    frame = gps_frame(
        np.random.default_rng(p["seed"]),
        np.array(p["vehicle_ids"]),
        np.array(p["depot_latitudes"]),
        np.array(p["depot_longitudes"]),
        np.array(p["trucks"]),
        int(datetime.fromisoformat(p["start_time"]).timestamp()),
        p["points_per_vehicle"],
        p["interval_s"],
        p["first_id"],
    )
    return frame.to_dicts()


def _plain(value):
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, np.ndarray):
        return value.tolist()
    raise TypeError(type(value))


class _Context:
    """Lookups shared by the pool builders."""

    def __init__(self, ds: Dataset):
        self.ds = ds
        t = ds.tables
        lockers = t["lockers"]
        self.locker_depot = lockers["depot_id"].to_numpy()
        reserved_lockers = np.concatenate([ds.reserved["D6"], ds.reserved["U6"]])
        self.free_lockers = lockers.filter(
            pl.col("status") == "ACTIVE", ~pl.col("id").is_in(reserved_lockers)
        )["id"].to_numpy()
        self.vehicles = t["vehicles"]
        self.active_vehicles = self.vehicles.filter(status="ACTIVE")["id"].to_numpy()
        customers = t["customers"]
        self.individuals = customers.filter(
            pl.col("customer_type") == "INDIVIDUAL", ~pl.col("id").is_in(ds.reserved["D4"])
        )["id"].to_numpy()
        self.shipments = t["shipments"]
        self.free_shipments = self.shipments.filter(~pl.col("id").is_in(ds.reserved["shipments"]))
        facilities = world.facilities()
        self.hub_of_depot = {
            f.id: world.nearest_hub(f, facilities).id
            for f in facilities
            if f.facility_type == "DEPOT"
        }

    def shipments_of(self, scenario: str) -> pl.DataFrame:
        return self.shipments.filter(pl.col("id").is_in(self.ds.reserved[scenario])).sort("id")

    def now(self, i: int) -> str:
        return iso(NOW_TS + 60 * i)

    def point_near(self, r: np.random.Generator, city: int, spread: float) -> tuple[float, float]:
        c = CITIES[city]
        return round(c.lat + r.normal(0, spread), 6), round(c.lon + r.normal(0, spread * 1.5), 6)


# --- create ------------------------------------------------------------------


def _c1(ctx: _Context, r, ids: Ids, n: int) -> list[dict]:
    first, last = ctx.ds.names.people(r, n)
    new_ids = [ids.take("customers") for _ in range(n)]
    business = r.random(n) < 0.05
    companies = ctx.ds.names.company(r, n)
    return [
        {
            "customer_id": new_ids[i],
            "customer_type": "BUSINESS" if business[i] else "INDIVIDUAL",
            "first_name": first[i],
            "last_name": last[i],
            "company_name": companies[i] if business[i] else None,
            "email": email,
            "phone": phone,
            "created_at": ctx.now(i),
        }
        for i, (email, phone) in enumerate(
            zip(emails(first, last, new_ids), phones(r, n), strict=True)
        )
    ]


def _c2(ctx: _Context, r, ids: Ids, n: int) -> list[dict]:
    shipment_ids = [ids.take("shipments") for _ in range(n)]
    event_ids = [ids.take("tracking_events") for _ in range(n)]
    first, last = ctx.ds.names.people(r, n)
    rows = []
    for i in range(n):
        source, target = r.choice(ctx.free_lockers, 2, replace=False)
        rows.append(
            {
                "shipment_id": shipment_ids[i],
                "event_id": event_ids[i],
                "tracking_number": tracking_numbers(np.array([shipment_ids[i]]))[0],
                "sender_id": r.choice(ctx.individuals),
                "recipient_name": f"{first[i]} {last[i]}",
                "recipient_phone": phones(r, 1)[0],
                "recipient_email": emails([first[i]], [last[i]], [shipment_ids[i]])[0],
                "source_locker_id": source,
                "target_locker_id": target,
                "size_class": r.choice(SIZE_CLASSES),
                "created_at": ctx.now(i),
            }
        )
    return rows


def _c3(ctx: _Context, r, ids: Ids, n: int) -> list[dict]:
    vehicles, lat, lon, truck = vehicle_positions(ctx.ds)
    active = np.isin(vehicles, ctx.active_vehicles)
    rows = []
    for i in range(n):
        pick = r.choice(np.flatnonzero(active), C3_VEHICLES, replace=False)
        rows.append(
            {
                "first_id": ids.take("gps_positions", C3_VEHICLES * C3_POINTS),
                "vehicle_ids": vehicles[pick],
                "depot_latitudes": lat[pick],
                "depot_longitudes": lon[pick],
                "trucks": truck[pick],
                "start_time": iso(NOW_TS + DAY_S + i * C3_POINTS * C3_INTERVAL_S),
                "points_per_vehicle": C3_POINTS,
                "interval_s": C3_INTERVAL_S,
                "seed": int(r.integers(2**31)),
            }
        )
    return rows


def _c4(ctx: _Context, r, ids: Ids, n: int) -> list[dict]:
    vehicles = ctx.vehicles.sort("id")
    rows = []
    for i in range(n):
        vehicle = r.choice(ctx.active_vehicles)
        v = vehicles.row(int(vehicle) - 1, named=True)
        lat, lon = ctx.point_near(r, v["depot_id"] - 1, 0.03)
        telemetry = {"fuelLevel": round(r.uniform(0.1, 1), 2)}
        if v["vehicle_type"] == "TRUCK":
            telemetry["cargoTemperatureC"] = round(r.normal(4, 1.5), 1)
        rows.append(
            {
                "gps_id": ids.take("gps_positions"),
                "vehicle_id": vehicle,
                "recorded_at": ctx.now(i),
                "latitude": lat,
                "longitude": lon,
                "speed_mps": round(r.uniform(0, 25), 2),
                "heading": r.integers(0, 360),
                "telemetry": telemetry,
            }
        )
    return rows


def _c5(ctx: _Context, r, ids: Ids, n: int) -> list[dict]:
    """Dates after the last PLANNED route: the depot has no route that day."""
    depots = np.arange(1, len(CITIES) + 1)
    pairs = [(d, day) for day in range(n // len(depots) + 1) for d in r.permutation(depots)][:n]
    rows = []
    for depot, day in pairs:
        route_date = TODAY + timedelta(days=PLANNED_DAYS + 1 + day)
        rows.append(
            {
                "route_id": ids.take("routes"),
                "first_stop_id": ids.take("route_stops", C5_MAX_STOPS),
                "depot_id": depot,
                "route_date": route_date.isoformat(),
                "start_time": iso(day_ts(route_date) + ROUTE_START_S),
                "max_stops": C5_MAX_STOPS,
            }
        )
    return rows


def _c6(ctx: _Context, r, ids: Ids, n: int) -> list[dict]:
    rows = []
    for i in range(n):
        locker_id = ids.take("lockers")
        city = r.integers(len(CITIES))
        lat, lon = ctx.point_near(r, city, 0.04)
        rows.append(
            {
                "locker_id": locker_id,
                "first_compartment_id": ids.take("compartments", C6_MAX_COMPARTMENTS),
                "code": f"{CITIES[city].code}{locker_id:05d}",
                "depot_id": city + 1,
                "city": CITIES[city].name,
                "address": ctx.ds.names.address(r, 1)[0],
                "latitude": lat,
                "longitude": lon,
                "created_at": ctx.now(i),
                "layout": {"S": r.integers(8, 13), "M": r.integers(10, 15), "L": r.integers(6, 11)},
            }
        )
    return rows


# --- read --------------------------------------------------------------------


def _r1(ctx: _Context, r, ids: Ids, n: int) -> list[dict]:
    picked = ctx.free_shipments.sample(n, seed=int(r.integers(2**31)))
    return [{"tracking_number": t} for t in picked["tracking_number"]]


def _r2(ctx: _Context, r, ids: Ids, n: int) -> list[dict]:
    """Business customers with many shipments; 90 days; a status filter; first page of 50."""
    counts = (
        ctx.shipments.group_by("sender_id")
        .len()
        .join(ctx.ds.tables["customers"], left_on="sender_id", right_on="id")
        .filter(customer_type="BUSINESS")
        .sort("len", "sender_id", descending=True)
    )
    top = counts["sender_id"].to_numpy()[: max(n, len(counts) // 4)]
    rows = []
    for _ in range(n):
        end = r.integers(HISTORY_START_TS + 90 * DAY_S, END_TS) // DAY_S * DAY_S
        rows.append(
            {
                "customer_id": r.choice(top),
                "date_from": iso(end - 90 * DAY_S),
                "date_to": iso(end),
                "statuses": STATUS_FILTERS[r.integers(len(STATUS_FILTERS))],
                "limit": 50,
            }
        )
    return rows


def _r3(ctx: _Context, r, ids: Ids, n: int) -> list[dict]:
    weights = np.array([c.weight for c in CITIES], float)
    rows = []
    for _ in range(n):
        lat, lon = ctx.point_near(r, r.choice(len(CITIES), p=weights / weights.sum()), 0.03)
        rows.append(
            {
                "latitude": lat,
                "longitude": lon,
                "size_class": r.choice(SIZE_CLASSES),
                "radius_m": 5000,
                "limit": 5,
            }
        )
    return rows


def _r4(ctx: _Context, r, ids: Ids, n: int) -> list[dict]:
    days = gps_days()
    pairs = {(v, d) for v in ctx.active_vehicles for d in range(GPS_DAYS)}
    picked = r.choice(len(pairs), n, replace=False)
    ordered = sorted(pairs)
    return [{"vehicle_id": ordered[i][0], "date": days[ordered[i][1]].isoformat()} for i in picked]


def _r5(ctx: _Context, r, ids: Ids, n: int) -> list[dict]:
    """Lockers whose depots belong to different hubs (different regions)."""
    hub_of = ctx.hub_of_depot
    rows = []
    while len(rows) < n:
        a, b = r.choice(ctx.free_lockers, 2, replace=False)
        if hub_of[ctx.locker_depot[a - 1]] != hub_of[ctx.locker_depot[b - 1]]:
            rows.append({"source_locker_id": a, "target_locker_id": b})
    return rows


def _r6(ctx: _Context, r, ids: Ids, n: int) -> list[dict]:
    """(depot, month) pairs from the last 12 complete months."""
    months = []
    first = TODAY.replace(day=1)
    for _ in range(12):
        start = (first - timedelta(days=1)).replace(day=1)
        months.append((start, first))
        first = start
    pairs = [(d, m) for d in range(1, len(CITIES) + 1) for m in range(len(months))]
    picked = r.choice(len(pairs), n, replace=False)
    return [
        {
            "depot_id": pairs[i][0],
            "month_start": months[pairs[i][1]][0].isoformat(),
            "month_end": months[pairs[i][1]][1].isoformat(),
        }
        for i in picked
    ]


# --- update ------------------------------------------------------------------


def _u1(ctx: _Context, r, ids: Ids, n: int) -> list[dict]:
    """COLLECTED → IN_HUB, at the hub of the source depot (as in the generated events)."""
    rows = []
    for i, s in enumerate(ctx.shipments_of("U1").iter_rows(named=True)):
        hub = ctx.hub_of_depot[ctx.locker_depot[s["source_locker_id"] - 1]]
        rows.append(
            {
                "tracking_number": s["tracking_number"],
                "expected_status": STATUSES[COLLECTED],
                "new_status": STATUSES[IN_HUB],
                "facility_id": hub,
                "event_id": ids.take("tracking_events"),
                "event_time": ctx.now(i),
            }
        )
    return rows


def _u1_scale(ctx: _Context, r, ids: Ids) -> list[dict]:
    """Every shipment whose next status has a facility (as in the generated events):
    DROPPED_OFF → COLLECTED at the source depot, COLLECTED → IN_HUB at its hub,
    IN_HUB → OUT_FOR_DELIVERY at the target depot; in random order."""
    transitions = {
        STATUSES[DROPPED_OFF]: (STATUSES[COLLECTED], lambda src, tgt: src),
        STATUSES[COLLECTED]: (STATUSES[IN_HUB], lambda src, tgt: ctx.hub_of_depot[src]),
        STATUSES[IN_HUB]: (STATUSES[OUT_FOR_DELIVERY], lambda src, tgt: tgt),
    }
    shipments = ctx.shipments.filter(pl.col("status").is_in(list(transitions))).sort("id")
    rows = []
    for i, k in enumerate(r.permutation(shipments.height)):
        s = shipments.row(int(k), named=True)
        new_status, facility = transitions[s["status"]]
        src = ctx.locker_depot[s["source_locker_id"] - 1]
        tgt = ctx.locker_depot[s["target_locker_id"] - 1]
        rows.append(
            {
                "tracking_number": s["tracking_number"],
                "expected_status": s["status"],
                "new_status": new_status,
                "facility_id": facility(src, tgt),
                "event_id": ids.take("tracking_events"),
                "event_time": ctx.now(i),
            }
        )
    return rows


def _u2(ctx: _Context, r, ids: Ids, n: int) -> list[dict]:
    return [
        {
            "route_id": route,
            "first_event_id": ids.take("tracking_events", EVENT_BLOCK),
            "event_time": ctx.now(i),
        }
        for i, route in enumerate(ctx.ds.reserved["U2"])
    ]


def _u3(ctx: _Context, r, ids: Ids, n: int) -> list[dict]:
    """One PLANNED route per (depot, date); the new driver and vehicle have no route that day."""
    routes = ctx.ds.tables["routes"]
    planned = routes.filter(status="PLANNED").sort("id")
    one_per_day = planned.group_by("depot_id", "route_date", maintain_order=True).first()
    picked = one_per_day.sample(n, seed=int(r.integers(2**31))).sort("id")
    drivers = ctx.ds.tables["drivers"].filter(status="ACTIVE")
    vehicles = ctx.vehicles.filter(status="ACTIVE")
    rows = []
    for route in picked.iter_rows(named=True):
        busy = routes.filter(depot_id=route["depot_id"], route_date=route["route_date"])
        free_drivers = drivers.filter(
            pl.col("depot_id") == route["depot_id"],
            ~pl.col("id").is_in(busy["driver_id"].implode()),
        )["id"]
        free_vehicles = vehicles.filter(
            pl.col("depot_id") == route["depot_id"],
            ~pl.col("id").is_in(busy["vehicle_id"].implode()),
        )["id"]
        rows.append(
            {
                "route_id": route["id"],
                "driver_id": r.choice(free_drivers.to_numpy()),
                "vehicle_id": r.choice(free_vehicles.to_numpy()),
            }
        )
    return rows


def _u4(ctx: _Context, r, ids: Ids, n: int) -> list[dict]:
    """New target: ACTIVE, not reserved, with a FREE compartment of the shipment's size."""
    free = ctx.ds.tables["compartments"].filter(
        pl.col("status") == "FREE", pl.col("locker_id").is_in(ctx.free_lockers)
    )
    by_size = {
        s: np.unique(free.filter(size_class=s)["locker_id"].to_numpy()) for s in SIZE_CLASSES
    }
    rows = []
    for i, s in enumerate(ctx.shipments_of("U4").iter_rows(named=True)):
        candidates = by_size[s["size_class"]]
        candidates = candidates[candidates != s["target_locker_id"]]
        rows.append(
            {
                "tracking_number": s["tracking_number"],
                "new_target_locker_id": r.choice(candidates),
                "event_id": ids.take("tracking_events"),
                "event_time": ctx.now(i),
            }
        )
    return rows


def _u5(ctx: _Context, r, ids: Ids, n: int) -> list[dict]:
    """Each call closes the tariff the previous call of the same size class opened."""
    rows = []
    for i in range(n):
        size = SIZE_CLASSES[i % 3]
        step = i // 3 + 1
        rows.append(
            {
                "size_class": size,
                "price": round(TARIFF_PRICES[size][1] + 0.10 * step, 2),
                "valid_from": (TODAY + timedelta(days=30 + step)).isoformat(),
                "tariff_id": ids.take("tariffs"),
            }
        )
    return rows


def _u6(ctx: _Context, r, ids: Ids, n: int) -> list[dict]:
    return [
        {
            "locker_id": locker,
            "first_event_id": ids.take("tracking_events", EVENT_BLOCK),
            "event_time": ctx.now(i),
        }
        for i, locker in enumerate(ctx.ds.reserved["U6"])
    ]


# --- delete ------------------------------------------------------------------


def _d1(ctx: _Context, r, ids: Ids, n: int) -> list[dict]:
    return [{"tracking_number": t} for t in ctx.shipments_of("D1")["tracking_number"]]


def _d2(ctx: _Context, r, ids: Ids, n: int) -> list[dict]:
    """Each call deletes the next oldest day of GPS positions (1 / GPS_DAYS = 2 %)."""
    first = gps_days()[0]
    return [{"cutoff": iso(day_ts(first) + (i + 1) * DAY_S)} for i in range(n)]


def _d3(ctx: _Context, r, ids: Ids, n: int) -> list[dict]:
    """Each call deletes the picked-up shipments of the next 10 days (~2 %)."""
    return [{"cutoff": iso(HISTORY_START_TS + (i + 1) * D3_SLICE_DAYS * DAY_S)} for i in range(n)]


def _reserved(name: str, key: str):
    def build(ctx: _Context, r, ids: Ids, n: int) -> list[dict]:
        return [{key: value} for value in ctx.ds.reserved[name]]

    return build


BUILDERS = {
    "C1": _c1,
    "C2": _c2,
    "C3": _c3,
    "C4": _c4,
    "C5": _c5,
    "C6": _c6,
    "R1": _r1,
    "R2": _r2,
    "R3": _r3,
    "R4": _r4,
    "R5": _r5,
    "R6": _r6,
    "U1": _u1,
    "U2": _u2,
    "U3": _u3,
    "U4": _u4,
    "U5": _u5,
    "U6": _u6,
    "D1": _d1,
    "D2": _d2,
    "D3": _d3,
    "D4": _reserved("D4", "customer_id"),
    "D5": _reserved("D5", "vehicle_id"),
    "D6": _reserved("D6", "locker_id"),
}
