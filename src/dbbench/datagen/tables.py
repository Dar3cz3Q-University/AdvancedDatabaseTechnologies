"""The canonical dataset: every table as a polars DataFrame, ids 1..n in every table.

Besides realistic data, the tables contain the states listed in test-scenarios.md §8.
Records prepared for one data-changing scenario are kept in `Dataset.reserved`, so no other
scenario touches them (see params.py).
"""

import math
from dataclasses import dataclass, field
from datetime import date, timedelta

import numpy as np
import polars as pl
from faker import Faker

from dbbench.datagen import world
from dbbench.datagen.spec import (
    DAY_S,
    END_TS,
    GPS_DAYS,
    HISTORY_START_TS,
    PLANNED_DAYS,
    ROUTE_START_S,
    SHIFT_S,
    SHIFT_START_S,
    STOP_INTERVAL_S,
    TODAY,
    Size,
    day_ts,
    gps_days,
    pool_size,
    rng,
)
from dbbench.datagen.world import CITIES

STATUSES = np.array(
    [
        "CREATED",
        "DROPPED_OFF",
        "COLLECTED",
        "IN_HUB",
        "OUT_FOR_DELIVERY",
        "READY_FOR_PICKUP",
        "PICKED_UP",
        "CANCELLED",
        "EXPIRED",
        "RETURNED",
    ]
)
CREATED, DROPPED_OFF, COLLECTED, IN_HUB, OUT_FOR_DELIVERY = range(5)
READY_FOR_PICKUP, PICKED_UP, CANCELLED, EXPIRED, RETURNED = range(5, 10)
SIZE_CLASSES = np.array(["S", "M", "L"])

# Time between consecutive statuses of a delivered shipment, (min, max) seconds:
# → DROPPED_OFF, → COLLECTED, → IN_HUB, → OUT_FOR_DELIVERY, → READY_FOR_PICKUP, → PICKED_UP
STEP_S = np.array(
    [(3600, 86400), (7200, 43200), (14400, 57600), (21600, 86400), (3600, 28800), (600, 172800)]
)
PICKUP_DEADLINE_S = 2 * DAY_S
CANCELLED_SHARE, EXPIRED_SHARE = 0.02, 0.03
DETAILS = {
    CANCELLED: '{"reason": "SENDER_REQUEST"}',
    EXPIRED: '{"reason": "PICKUP_DEADLINE_EXCEEDED", "daysInLocker": 2}',
}

TARIFF_PERIODS = [(date(2025, 1, 1), date(2025, 12, 31)), (date(2026, 1, 1), None)]
TARIFF_PRICES = {"S": (11.99, 12.99), "M": (13.99, 14.99), "L": (16.99, 17.99)}

WAITING_PER_DEPOT = 30  # DROPPED_OFF shipments per depot, for C5
GPS_AR = 0.95  # GPS track: AR(1) walk around the depot, ~5 km spread
GPS_STEP_M = 1600
POLISH = str.maketrans("ąćęłńóśźżĄĆĘŁŃÓŚŹŻ", "acelnoszzACELNOSZZ")


class Names:
    """Small pools of Polish names and addresses; rows pick from them (Faker per row is slow)."""

    def __init__(self, seed: int):
        fake = Faker("pl_PL")
        fake.seed_instance(seed)
        people = [(fake.first_name_male(), fake.last_name_male()) for _ in range(500)]
        people += [(fake.first_name_female(), fake.last_name_female()) for _ in range(500)]
        self.first = np.array([p[0] for p in people])
        self.last = np.array([p[1] for p in people])
        self.addresses = np.array([fake.street_address() for _ in range(500)])
        self.companies = np.array([fake.company() for _ in range(300)])

    def people(self, r: np.random.Generator, n: int) -> tuple[np.ndarray, np.ndarray]:
        i = r.integers(0, len(self.first), n)
        return self.first[i], self.last[i]

    def address(self, r: np.random.Generator, n: int) -> np.ndarray:
        return self.addresses[r.integers(0, len(self.addresses), n)]

    def company(self, r: np.random.Generator, n: int) -> np.ndarray:
        return self.companies[r.integers(0, len(self.companies), n)]


def emails(first, last, suffix) -> list[str]:
    return [
        f"{f}.{la}.{s}@example.com".lower().translate(POLISH).replace(" ", "")
        for f, la, s in zip(first, last, suffix, strict=True)
    ]


def phones(r: np.random.Generator, n: int) -> np.ndarray:
    return np.char.add("+48", r.integers(500_000_000, 900_000_000, n).astype(str))


def tracking_numbers(ids: np.ndarray) -> pl.Series:
    """Unique, not sequential: an affine bijection of the id modulo 10^12."""
    scrambled = (np.asarray(ids, np.int64) * 982_451_653 + 104_729) % 10**12
    return "PL" + pl.Series(scrambled).cast(pl.String).str.zfill(12)


def ts(values) -> pl.Series:
    return pl.from_epoch(pl.Series(np.asarray(values, np.int64)), "s")


def with_location(frame: pl.DataFrame) -> pl.DataFrame:
    """Adds `location` as WKT `POINT(longitude latitude)` after `longitude`, so the SQL
    loaders can fill their spatial column straight from the file."""
    point = frame.select(location=pl.format("POINT({} {})", "longitude", "latitude")).to_series()
    return frame.insert_column(frame.columns.index("longitude") + 1, point)


def null_where(series: pl.Series, mask: np.ndarray) -> pl.Series:
    return series.scatter(np.flatnonzero(mask), None)


@dataclass
class Dataset:
    size: Size
    seed: int
    names: Names
    tables: dict[str, pl.DataFrame] = field(default_factory=dict)  # gps_positions: not kept
    reserved: dict[str, np.ndarray] = field(default_factory=dict)  # scenario → ids

    def col(self, table: str, column: str) -> np.ndarray:
        return self.tables[table][column].to_numpy()


def build(size: Size, seed: int) -> Dataset:
    ds = Dataset(size, seed, Names(seed))
    facilities = world.facilities()
    _facilities(ds, facilities)
    _tariffs(ds)
    _customers(ds)
    _lockers(ds)
    _compartments(ds)
    _fleet(ds)
    _routes(ds)
    _route_stops(ds)
    _shipments(ds, facilities)
    return ds


# --- network -----------------------------------------------------------------


def _facilities(ds: Dataset, facilities: list[world.Facility]) -> None:
    r = rng(ds.seed, "facilities")
    ds.tables["facilities"] = with_location(
        pl.DataFrame(
            {
                "id": [f.id for f in facilities],
                "code": [f.code for f in facilities],
                "facility_type": [f.facility_type for f in facilities],
                "name": [f.name for f in facilities],
                "city": [f.city.name for f in facilities],
                "address": ds.names.address(r, len(facilities)),
                "latitude": [round(f.lat, 6) for f in facilities],
                "longitude": [round(f.lon, 6) for f in facilities],
            }
        )
    )
    links = world.connections(facilities)
    ds.tables["facility_connections"] = pl.DataFrame(
        {
            "id": range(1, len(links) + 1),
            "from_facility_id": [c.from_id for c in links],
            "to_facility_id": [c.to_id for c in links],
            "distance_m": [c.distance_m for c in links],
            "transit_time_s": [c.transit_time_s for c in links],
        }
    )


def _tariffs(ds: Dataset) -> None:
    rows = [
        (size, TARIFF_PRICES[size][p], valid_from, valid_to)
        for p, (valid_from, valid_to) in enumerate(TARIFF_PERIODS)
        for size in SIZE_CLASSES
    ]  # id = period × 3 + size index + 1
    ds.tables["tariffs"] = pl.DataFrame(
        {
            "id": range(1, len(rows) + 1),
            "size_class": [row[0] for row in rows],
            "price": [row[1] for row in rows],
            "valid_from": [row[2] for row in rows],
            "valid_to": [row[3] for row in rows],
        },
        schema_overrides={"valid_to": pl.Date},
    )


def _lockers(ds: Dataset) -> None:
    """D6: lockers without shipments – INACTIVE (decommissioned), so no other scenario
    picks them; they keep their compartments and route stops."""
    r = rng(ds.seed, "lockers")
    n, n_dep = ds.size.lockers, len(CITIES)
    weights = np.array([c.weight for c in CITIES], float)
    depot = np.concatenate(
        [np.arange(n_dep), r.choice(n_dep, n - n_dep, p=weights / weights.sum())]
    )
    lat = np.array([c.lat for c in CITIES])[depot] + r.normal(0, 0.04, n)
    lon = np.array([c.lon for c in CITIES])[depot] + r.normal(0, 0.06, n)
    status = np.where(r.random(n) < 0.03, "INACTIVE", "ACTIVE")
    status[:n_dep] = "ACTIVE"  # the first locker of each depot always takes parcels
    ids = np.arange(1, n + 1)
    d6 = np.sort(r.choice(ids[n_dep:], pool_size("D6"), replace=False))  # not the 1st per depot
    status[d6 - 1] = "INACTIVE"
    ds.reserved["D6"] = d6
    ds.tables["lockers"] = with_location(
        pl.DataFrame(
            {
                "id": ids,
                "code": [f"{CITIES[d].code}{i:05d}" for d, i in zip(depot, ids, strict=True)],
                "depot_id": depot + 1,  # depots have ids 1–25 in CITIES order
                "city": [CITIES[d].name for d in depot],
                "address": ds.names.address(r, n),
                "latitude": lat.round(6),
                "longitude": lon.round(6),
                "status": status,
                "created_at": ts(HISTORY_START_TS - r.integers(DAY_S, 3 * 365 * DAY_S, n)),
            }
        )
    )


def _compartments(ds: Dataset) -> None:
    r = rng(ds.seed, "compartments")
    lockers = ds.col("lockers", "id")
    counts = r.integers(20, 41, len(lockers))
    n = counts.sum()
    ds.tables["compartments"] = pl.DataFrame(
        {
            "id": np.arange(1, n + 1),
            "locker_id": np.repeat(lockers, counts),
            "size_class": SIZE_CLASSES[r.choice(3, n, p=[0.4, 0.35, 0.25])],
            "status": np.where(r.random(n) < 0.6, "OCCUPIED", "FREE"),
        }
    )


# --- customers, fleet, routes ------------------------------------------------


def _customers(ds: Dataset) -> None:
    r = rng(ds.seed, "customers")
    n = ds.size.customers
    ids = np.arange(1, n + 1)
    business = r.random(n) < 0.05
    first, last = ds.names.people(r, n)
    company = null_where(pl.Series(ds.names.company(r, n)), ~business)
    ds.tables["customers"] = pl.DataFrame(
        {
            "id": ids,
            "customer_type": np.where(business, "BUSINESS", "INDIVIDUAL"),
            "first_name": first,
            "last_name": last,
            "company_name": company,
            "email": emails(first, last, ids),
            "phone": phones(r, n),
            "created_at": ts(HISTORY_START_TS - r.integers(0, 3 * 365 * DAY_S, n)),
        }
    )


def _fleet(ds: Dataset) -> None:
    """D5: RETIRED vehicles, one per depot, with GPS history and past routes."""
    r = rng(ds.seed, "fleet")
    n_dep, vpd, dpd = len(CITIES), ds.size.vehicles_per_depot, ds.size.drivers_per_depot
    depot_ids = np.arange(1, n_dep + 1)

    nv = n_dep * vpd
    ids = np.arange(1, nv + 1)
    depot = np.repeat(depot_ids, vpd)
    truck = r.random(nv) < 0.2
    status = np.full(nv, "ACTIVE", dtype=object)
    # At most one vehicle per depot is not ACTIVE, so every depot can still fill its routes.
    picked = r.permutation(depot_ids)[: pool_size("D5") + 4]
    first_of_depot = (picked - 1) * vpd + 1
    retired, in_service = first_of_depot[: pool_size("D5")], first_of_depot[pool_size("D5") :]
    status[retired - 1] = "RETIRED"
    status[in_service - 1] = "IN_SERVICE"
    ds.reserved["D5"] = np.sort(retired)
    ds.tables["vehicles"] = pl.DataFrame(
        {
            "id": ids,
            "registration_number": [
                f"{CITIES[d - 1].code} {i:05d}" for d, i in zip(depot, ids, strict=True)
            ],
            "vehicle_type": np.where(truck, "TRUCK", "VAN"),
            "capacity_parcels": np.where(truck, r.integers(400, 801, nv), r.integers(100, 201, nv)),
            "depot_id": depot,
            "status": status.astype(str),
        }
    )

    nd = n_dep * dpd
    ids = np.arange(1, nd + 1)
    depot = np.repeat(depot_ids, dpd)
    inactive = (np.arange(nd) % dpd == 0) & ((depot - 1) % 5 == 0)  # 1st driver of every 5th depot
    first, last = ds.names.people(r, nd)
    years, numbers = r.integers(5, 26, nd), r.integers(0, 10_000, nd)
    ds.tables["drivers"] = pl.DataFrame(
        {
            "id": ids,
            "first_name": first,
            "last_name": last,
            "license_number": [
                f"{i:05d}/{y:02d}/{k:04d}" for i, y, k in zip(ids, years, numbers, strict=True)
            ],
            "depot_id": depot,
            "status": np.where(inactive, "INACTIVE", "ACTIVE"),
        }
    )


def _route_days() -> list[date]:
    return [TODAY - timedelta(days=GPS_DAYS - i) for i in range(GPS_DAYS + 1 + PLANNED_DAYS)]


def _routes(ds: Dataset) -> None:
    """Routes of every depot from TODAY - GPS_DAYS to TODAY + PLANNED_DAYS: past ones COMPLETED,
    today's IN_PROGRESS, future ones PLANNED. Each depot keeps drivers and vehicles without a
    route every day (U3, C5). U2: one IN_PROGRESS route in each of the biggest depots."""
    r = rng(ds.seed, "routes")
    n_dep, k = len(CITIES), ds.size.routes_per_depot_day
    vpd, dpd = ds.size.vehicles_per_depot, ds.size.drivers_per_depot
    days = np.array(_route_days(), dtype="datetime64[D]")
    day = np.repeat(np.arange(len(days)), n_dep)  # one row per (day, depot)
    depot = np.tile(np.arange(n_dep), len(days))
    current = days[day] >= np.datetime64(TODAY)

    def assign(active: np.ndarray, per_depot: int) -> np.ndarray:
        """k distinct people / vehicles of the depot per day; today and later: ACTIVE only."""
        key = r.random((len(day), per_depot)) + np.where(current[:, None] & ~active[depot], 2, 0)
        return (depot[:, None] * per_depot + np.argsort(key, axis=1)[:, :k] + 1).ravel()

    vehicle = assign(ds.col("vehicles", "status").reshape(n_dep, vpd) == "ACTIVE", vpd)
    driver = assign(ds.col("drivers", "status").reshape(n_dep, dpd) == "ACTIVE", dpd)
    route_date = np.repeat(days[day], k)
    status = np.where(
        route_date < np.datetime64(TODAY),
        "COMPLETED",
        np.where(route_date == np.datetime64(TODAY), "IN_PROGRESS", "PLANNED"),
    )
    ds.tables["routes"] = pl.DataFrame(
        {
            "id": np.arange(1, len(route_date) + 1),
            "route_date": route_date,
            "depot_id": np.repeat(depot + 1, k),
            "driver_id": driver,
            "vehicle_id": vehicle,
            "status": status,
        }
    )

    weights = np.array([c.weight for c in CITIES])
    biggest = np.argsort(-weights, kind="stable")[: pool_size("U2")]
    ds.reserved["U2"] = np.sort((GPS_DAYS * n_dep + biggest) * k + 1)  # 1st route today


def _route_stops(ds: Dataset) -> None:
    """10–25 lockers of the depot per route. Each D6 locker is a stop of its depot's 1st route."""
    r = rng(ds.seed, "route_stops")
    lockers = ds.tables["lockers"]
    by_depot = {d: g["id"].to_numpy() for (d,), g in lockers.group_by("depot_id")}
    active = {
        d: g["id"].to_numpy() for (d,), g in lockers.filter(status="ACTIVE").group_by("depot_id")
    }
    d6 = lockers.filter(pl.col("id").is_in(ds.reserved["D6"]))
    d6_by_depot = {d: g["id"].to_numpy() for (d,), g in d6.group_by("depot_id")}

    routes = ds.tables["routes"]
    route_ids = routes["id"].to_numpy()
    depots = routes["depot_id"].to_numpy()
    past = (routes["route_date"] < TODAY).to_numpy()
    seen: set[int] = set()
    stop_route, stop_locker, stop_order = [], [], []
    for route, depot, is_past in zip(route_ids, depots, past, strict=True):
        pool = np.sort(by_depot[depot] if is_past else active[depot])
        chosen = r.choice(pool, min(r.integers(10, 26), len(pool)), replace=False)
        if depot not in seen:
            seen.add(depot)
            forced = d6_by_depot.get(depot, np.array([], np.int64))
            chosen = np.concatenate([forced, chosen[~np.isin(chosen, forced)]])
        stop_route.append(np.full(len(chosen), route))
        stop_locker.append(chosen)
        stop_order.append(np.arange(1, len(chosen) + 1))

    stop_route, order = np.concatenate(stop_route), np.concatenate(stop_order)
    route_day = ds.col("routes", "route_date").astype("datetime64[s]").astype(np.int64)
    planned = route_day[stop_route - 1] + ROUTE_START_S + order * STOP_INTERVAL_S
    actual = planned + r.integers(-300, 900, len(planned))
    route_status = ds.col("routes", "status")[stop_route - 1]
    arrived = (route_status == "COMPLETED") | ((route_status == "IN_PROGRESS") & (actual < END_TS))
    ds.tables["route_stops"] = pl.DataFrame(
        {
            "id": np.arange(1, len(stop_route) + 1),
            "route_id": stop_route,
            "locker_id": np.concatenate(stop_locker),
            "stop_order": order,
            "planned_arrival": ts(planned),
            "actual_arrival": null_where(ts(actual), ~arrived),
        }
    )


# --- shipments and tracking events --------------------------------------------


def _pick_other(r: np.random.Generator, pool: np.ndarray, avoid: np.ndarray) -> np.ndarray:
    """One locker from the pool per row, different from `avoid` in that row."""
    i = r.integers(0, len(pool), len(avoid))
    return np.where(pool[i] == avoid, pool[(i + 1) % len(pool)], pool[i])


def _shipments(ds: Dataset, facilities: list[world.Facility]) -> None:
    """Shipments run through the status flow; the status is the last event before END.

    Shipments prepared for a scenario get a creation time that puts them in the required status
    at END: D1 CREATED, U1 COLLECTED, U4 IN_HUB, U6 CREATED…IN_HUB towards one locker,
    U2 OUT_FOR_DELIVERY on one route, C5 DROPPED_OFF in every depot. D4: individual customers
    with 10–50 shipments, none of them prepared for another scenario."""
    r = rng(ds.seed, "shipments")
    n = ds.size.shipments
    lockers = ds.tables["lockers"]
    locker_ids = lockers["id"].to_numpy()
    locker_depot = lockers["depot_id"].to_numpy()
    d6 = np.isin(locker_ids, ds.reserved["D6"])
    usable = locker_ids[~d6]
    pending = locker_ids[(lockers["status"] == "ACTIVE").to_numpy() & ~d6]
    u6 = np.sort(r.choice(pending[pending > len(CITIES)], pool_size("U6"), replace=False))
    ds.reserved["U6"] = u6
    pending = pending[~np.isin(pending, u6)]  # targets of the other prepared shipments

    groups: list[tuple[str, np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = []

    def add(name: str, target: np.ndarray, status: int | np.ndarray, route: int = 0, source=None):
        m = len(target)
        source = _pick_other(r, pending, target) if source is None else source
        groups.append((name, source, target, np.broadcast_to(status, m), np.full(m, route)))

    for name, status in (("D1", CREATED), ("U1", COLLECTED), ("U4", IN_HUB)):
        source = r.choice(pending, pool_size(name))
        add(name, _pick_other(r, pending, source), status, source=source)
    for locker in u6:
        m = r.integers(5, 21)
        add("U6", np.full(m, locker), r.integers(CREATED, IN_HUB + 1, m))
    stops = ds.tables["route_stops"]
    for route in ds.reserved["U2"]:
        on_route = stops.filter(route_id=route)["locker_id"].to_numpy()
        targets = on_route[np.isin(on_route, pending)]
        add("U2", r.choice(targets, r.integers(100, 301)), OUT_FOR_DELIVERY, route=route)
    for depot in range(1, len(CITIES) + 1):
        sources = r.choice(pending[locker_depot[pending - 1] == depot], WAITING_PER_DEPOT)
        add("C5", _pick_other(r, pending, sources), DROPPED_OFF, source=sources)
    n_forced = sum(len(g[1]) for g in groups)
    source = r.choice(usable, n - n_forced)
    add("", _pick_other(r, usable, source), -1, source=source)

    group = np.concatenate([np.full(len(g[1]), g[0]) for g in groups])
    source, target, forced_status, route = (
        np.concatenate([g[i] for g in groups]) for i in (1, 2, 3, 4)
    )
    forced = forced_status >= 0

    # status chain and event times relative to creation (t0)
    u = r.random(n)
    cancelled = ~forced & (u < CANCELLED_SHARE)
    expired = ~forced & (u >= CANCELLED_SHARE) & (u < CANCELLED_SHARE + EXPIRED_SHARE)
    codes = np.full((n, 8), -1)
    offset = np.zeros((n, 8), np.int64)
    codes[:, :7] = np.arange(7)
    offset[:, 1:7] = np.cumsum(r.integers(STEP_S[:, 0], STEP_S[:, 1], (n, 6)), axis=1)
    codes[expired, 6:] = [EXPIRED, RETURNED]
    offset[expired, 6] = offset[expired, 5] + PICKUP_DEADLINE_S
    offset[expired, 7] = offset[expired, 6] + r.integers(43_200, 129_600, expired.sum())
    codes[cancelled, 1:] = -1
    codes[cancelled, 1] = CANCELLED
    offset[cancelled, 1] = r.integers(600, 86_400, cancelled.sum())

    t0 = r.integers(HISTORY_START_TS, END_TS, n)
    k = forced_status[forced]
    rows = np.flatnonzero(forced)
    gap = offset[rows, k + 1] - offset[rows, k]
    t0[forced] = (
        END_TS - offset[rows, k] - (r.uniform(0.05, 0.95, len(rows)) * gap).astype(np.int64)
    )

    # ids in creation order, as an auto-increment key would give
    order = np.argsort(t0, kind="stable")
    group, source, target, route, t0 = (
        group[order],
        source[order],
        target[order],
        route[order],
        t0[order],
    )
    forced, codes, offset = forced[order], codes[order], offset[order]
    ids = np.arange(1, n + 1)
    times = t0[:, None] + offset
    present = (codes >= 0) & (times < END_TS)
    last = present.sum(axis=1) - 1
    status = codes[ids - 1, last]

    customers = ds.tables["customers"]
    business = customers.filter(customer_type="BUSINESS")["id"].to_numpy()
    individual = customers.filter(customer_type="INDIVIDUAL")["id"].to_numpy()
    weight = 1 / np.arange(1, len(business) + 1) ** 0.8  # a few large business senders
    sender = np.where(
        r.random(n) < 0.5,
        r.permutation(business)[r.choice(len(business), n, p=weight / weight.sum())],
        r.choice(individual, n),
    )
    all_count = np.bincount(sender, minlength=len(customers) + 1)
    forced_count = np.bincount(sender[forced], minlength=len(customers) + 1)
    eligible = individual[
        (all_count[individual] >= 10)
        & (all_count[individual] <= 50)
        & (forced_count[individual] == 0)
    ]
    ds.reserved["D4"] = np.sort(r.choice(eligible, pool_size("D4"), replace=False))
    for name in ("D1", "U1", "U4"):
        ds.reserved[name] = ids[group == name]
    ds.reserved["shipments"] = ids[forced | np.isin(sender, ds.reserved["D4"])]

    # OUT_FOR_DELIVERY shipments ride on a route of the target depot today
    today = ds.tables["routes"].filter(route_date=TODAY)
    other_routes = {
        d: g["id"].to_numpy()
        for (d,), g in today.filter(~pl.col("id").is_in(ds.reserved["U2"])).group_by("depot_id")
    }
    for i in np.flatnonzero((status == OUT_FOR_DELIVERY) & (route == 0)):
        route[i] = r.choice(np.sort(other_routes[locker_depot[target[i] - 1]]))

    size_index = r.choice(3, n, p=[0.45, 0.35, 0.2])
    period = (t0 >= day_ts(TARIFF_PERIODS[1][0])).astype(int)
    prices = np.array([TARIFF_PRICES[s] for s in SIZE_CLASSES])  # [size, period]
    first, last_name = ds.names.people(r, n)
    has_email = r.random(n) < 0.7
    ds.tables["shipments"] = pl.DataFrame(
        {
            "id": ids,
            "tracking_number": tracking_numbers(ids),
            "sender_id": sender,
            "recipient_name": np.char.add(np.char.add(first, " "), last_name),
            "recipient_phone": phones(r, n),
            "recipient_email": null_where(pl.Series(emails(first, last_name, ids)), ~has_email),
            "source_locker_id": source,
            "target_locker_id": target,
            "size_class": SIZE_CLASSES[size_index],
            "tariff_id": period * 3 + size_index + 1,
            "price": prices[size_index, period],
            "status": STATUSES[status],
            "route_id": null_where(pl.Series(route), route == 0),
            "created_at": ts(t0),
            "updated_at": ts(times[ids - 1, last]),
        }
    )

    # one tracking event per status reached before END, in shipment order
    row, pos = np.nonzero(present)
    code = codes[row, pos]
    hub_of = np.zeros(len(facilities) + 1, np.int64)
    for f in facilities:
        if f.facility_type == "DEPOT":
            hub_of[f.id] = world.nearest_hub(f, facilities).id
    src_depot, tgt_depot = locker_depot[source[row] - 1], locker_depot[target[row] - 1]
    facility = np.select(
        [code == COLLECTED, code == IN_HUB, code == OUT_FOR_DELIVERY],
        [src_depot, hub_of[src_depot], tgt_depot],
        0,
    )
    locker = np.select(
        [
            np.isin(code, [DROPPED_OFF, RETURNED]),
            np.isin(code, [READY_FOR_PICKUP, PICKED_UP, EXPIRED]),
        ],
        [source[row], target[row]],
        0,
    )
    details = pl.Series(np.select([code == c for c in DETAILS], list(DETAILS.values()), ""))
    ds.tables["tracking_events"] = pl.DataFrame(
        {
            "id": np.arange(1, len(row) + 1),
            "shipment_id": ids[row],
            "status": STATUSES[code],
            "event_time": ts(times[row, pos]),
            "facility_id": null_where(pl.Series(facility), facility == 0),
            "locker_id": null_where(pl.Series(locker), locker == 0),
            "details": null_where(details, details == ""),
        }
    )


# --- GPS positions (streamed: 10M rows do not need to stay in memory) ---------


def gps_frame(
    r: np.random.Generator,
    vehicle_ids: np.ndarray,
    depot_lat: np.ndarray,
    depot_lon: np.ndarray,
    truck: np.ndarray,
    start_ts: int,
    points: int,
    interval_s: int,
    first_id: int,
) -> pl.DataFrame:
    """`points` positions per vehicle from start_ts, every interval_s seconds, ids in time order.
    Track: AR(1) walk around the depot. Telemetry: vans report fuel, trucks also cargo
    temperature (two document shapes)."""
    v = len(vehicle_ids)
    x, y = np.empty((v, points)), np.empty((v, points))
    spread = GPS_STEP_M / math.sqrt(1 - GPS_AR**2)
    x[:, 0], y[:, 0] = r.normal(0, spread, v), r.normal(0, spread, v)
    for j in range(1, points):
        x[:, j] = GPS_AR * x[:, j - 1] + r.normal(0, GPS_STEP_M, v)
        y[:, j] = GPS_AR * y[:, j - 1] + r.normal(0, GPS_STEP_M, v)
    t = start_ts + r.integers(0, interval_s, v)[:, None] + np.arange(points) * interval_s
    lat = depot_lat[:, None] + y / 111_320
    lon = depot_lon[:, None] + x / (111_320 * np.cos(np.radians(depot_lat)))[:, None]
    speed = np.where(r.random((v, points)) < 0.25, 0, r.uniform(2, 25, (v, points)))
    fuel = r.uniform(0.5, 1, v)[:, None] - 0.4 * np.arange(points) / points
    temperature = r.normal(4, 1.5, (v, points))

    order = np.argsort(t, axis=None, kind="stable")

    def flat(a: np.ndarray) -> np.ndarray:
        return a.ravel()[order]

    fuel_s = pl.Series(flat(fuel).round(2)).cast(pl.String)
    temp_s = pl.Series(flat(temperature).round(1)).cast(pl.String)
    van = pl.concat_str([pl.lit('{"fuelLevel": '), fuel_s, pl.lit("}")])
    lorry = pl.concat_str(
        [pl.lit('{"fuelLevel": '), fuel_s, pl.lit(', "cargoTemperatureC": '), temp_s, pl.lit("}")]
    )
    is_truck = pl.Series(np.repeat(truck, points)[order])
    frame = pl.DataFrame(
        {
            "id": np.arange(first_id, first_id + v * points),
            "vehicle_id": np.repeat(vehicle_ids, points)[order],
            "recorded_at": ts(flat(t)),
            "latitude": flat(lat).round(6),
            "longitude": flat(lon).round(6),
            "speed_mps": flat(speed).round(2),
            "heading": flat(r.integers(0, 360, (v, points))),
            "telemetry": pl.select(pl.when(is_truck).then(lorry).otherwise(van)).to_series(),
        }
    )
    return with_location(frame)


def vehicle_positions(ds: Dataset) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Vehicle ids, latitude / longitude of their depot, truck flag."""
    vehicles = ds.tables["vehicles"]
    depots = ds.tables["facilities"].select("id", "latitude", "longitude")
    joined = vehicles.join(depots, left_on="depot_id", right_on="id", how="left").sort("id")
    return (
        joined["id"].to_numpy(),
        joined["latitude"].to_numpy(),
        joined["longitude"].to_numpy(),
        (joined["vehicle_type"] == "TRUCK").to_numpy(),
    )


def write_gps(ds: Dataset, file, **csv_options) -> int:
    """Every vehicle (also RETIRED ones, for D5) reports during the shift of each of the
    GPS_DAYS days. Written day by day, ids in time order."""
    r = rng(ds.seed, "gps_positions")
    points = ds.size.gps_per_vehicle_day
    vehicles, lat, lon, truck = vehicle_positions(ds)
    next_id = 1
    for i, d in enumerate(gps_days()):
        frame = gps_frame(
            r,
            vehicles,
            lat,
            lon,
            truck,
            day_ts(d) + SHIFT_START_S,
            points,
            SHIFT_S // points,
            next_id,
        )
        frame.write_csv(file, include_header=i == 0, **csv_options)
        next_id += frame.height
    return next_id - 1
