import hashlib
import json
from datetime import date

import polars as pl
import pytest
from conftest import TEST_SEED, TEST_SIZE

from dbbench.datagen.files import SCHEMA, read_table
from dbbench.datagen.generator import generate
from dbbench.datagen.params import expand_gps_batch, load_pool
from dbbench.datagen.spec import TODAY, pool_size

SIZE, SEED = TEST_SIZE, TEST_SEED
SCENARIOS = {f"{op}{i}" for op in "CRUD" for i in range(1, 7)}

FOREIGN_KEYS = {
    ("facility_connections", "from_facility_id"): "facilities",
    ("facility_connections", "to_facility_id"): "facilities",
    ("lockers", "depot_id"): "facilities",
    ("compartments", "locker_id"): "lockers",
    ("vehicles", "depot_id"): "facilities",
    ("drivers", "depot_id"): "facilities",
    ("routes", "depot_id"): "facilities",
    ("routes", "driver_id"): "drivers",
    ("routes", "vehicle_id"): "vehicles",
    ("route_stops", "route_id"): "routes",
    ("route_stops", "locker_id"): "lockers",
    ("shipments", "sender_id"): "customers",
    ("shipments", "source_locker_id"): "lockers",
    ("shipments", "target_locker_id"): "lockers",
    ("shipments", "tariff_id"): "tariffs",
    ("shipments", "route_id"): "routes",
    ("tracking_events", "shipment_id"): "shipments",
    ("tracking_events", "facility_id"): "facilities",
    ("tracking_events", "locker_id"): "lockers",
    ("gps_positions", "vehicle_id"): "vehicles",
}


@pytest.fixture(scope="module")
def out(dataset_dir):
    return dataset_dir


@pytest.fixture(scope="module")
def t(out):
    """All tables, read back from the CSV files."""
    return {
        p.stem: pl.read_csv(p, try_parse_dates=True, infer_schema_length=None)
        for p in out.glob("*.csv")
    }


@pytest.fixture(scope="module")
def pools(out):
    return {s: load_pool(out / "params", s) for s in SCENARIOS}


def ids_of(pool: list[dict], key: str) -> list:
    return [p[key] for p in pool]


# --- dataset -----------------------------------------------------------------


def test_row_counts(out, t):
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["counts"] == {name: frame.height for name, frame in t.items()}
    assert len(t) == 13
    assert t["shipments"].height == SIZE.shipments
    assert t["customers"].height == SIZE.customers
    assert t["lockers"].height == SIZE.lockers
    assert t["gps_positions"].height == SIZE.gps_positions
    for name, frame in t.items():
        assert frame["id"].to_list() == list(range(1, frame.height + 1)), name


def test_files_match_the_schema(out):
    for table, columns in SCHEMA.items():
        frame = read_table(out, table)
        assert frame.columns == list(columns), table
    gps = read_table(out, "gps_positions").row(0, named=True)
    assert gps["location"] == f"POINT({gps['longitude']} {gps['latitude']})"
    assert gps["recorded_at"].tzinfo is not None


def test_foreign_keys(t):
    for (table, column), parent in FOREIGN_KEYS.items():
        values = t[table][column].drop_nulls()
        assert values.is_in(t[parent]["id"].implode()).all(), f"{table}.{column}"


def test_unique_business_keys(t):
    keys = [
        ("customers", "email"),
        ("facilities", "code"),
        ("lockers", "code"),
        ("shipments", "tracking_number"),
        ("vehicles", "registration_number"),
        ("drivers", "license_number"),
    ]
    for table, column in keys:
        assert t[table][column].is_unique().all(), f"{table}.{column}"


def test_shipment_status_is_its_last_event(t):
    last = (
        t["tracking_events"]
        .sort("id")
        .group_by("shipment_id", maintain_order=True)
        .last()
        .select("shipment_id", pl.col("status").alias("event_status"), "event_time")
    )
    joined = t["shipments"].join(last, left_on="id", right_on="shipment_id")
    assert joined.height == SIZE.shipments
    assert (joined["status"] == joined["event_status"]).all()
    assert (joined["updated_at"] == joined["event_time"]).all()


def test_same_seed_gives_the_same_files(out, tmp_path):
    def digests(directory):
        files = sorted(p for p in directory.rglob("*") if p.is_file())
        return {p.relative_to(directory): hashlib.sha256(p.read_bytes()).hexdigest() for p in files}

    generate(SIZE, SEED, tmp_path / "again")
    assert digests(tmp_path / "again") == digests(out)
    generate(SIZE, SEED + 1, tmp_path / "other")
    assert digests(tmp_path / "other") != digests(out)


# --- parameter pools ---------------------------------------------------------


def test_every_scenario_has_a_full_pool(out, pools):
    assert {p.stem for p in (out / "params").glob("*.json")} == SCENARIOS
    for scenario, pool in pools.items():
        assert len(pool) == pool_size(scenario), scenario
        assert len(set(ids_of(pool, "id"))) == len(pool), scenario


def test_pools_of_data_changing_scenarios_are_disjoint(t, pools):
    shipments = t["shipments"]
    pending = ["CREATED", "DROPPED_OFF", "COLLECTED", "IN_HUB"]
    touched = {
        "D1": ids_of(pools["D1"], "tracking_number"),
        "U1": ids_of(pools["U1"], "tracking_number"),
        "U4": ids_of(pools["U4"], "tracking_number"),
        "U2": shipments.filter(pl.col("route_id").is_in(ids_of(pools["U2"], "route_id")))[
            "tracking_number"
        ].to_list(),
        "U6": shipments.filter(
            pl.col("target_locker_id").is_in(ids_of(pools["U6"], "locker_id")),
            pl.col("status").is_in(pending),
        )["tracking_number"].to_list(),
        "D4": shipments.filter(pl.col("sender_id").is_in(ids_of(pools["D4"], "customer_id")))[
            "tracking_number"
        ].to_list(),
    }
    every = [s for values in touched.values() for s in values]
    assert len(every) == len(set(every))

    assert not set(ids_of(pools["U2"], "route_id")) & set(ids_of(pools["U3"], "route_id"))
    reserved_lockers = set(ids_of(pools["D6"], "locker_id")) | set(ids_of(pools["U6"], "locker_id"))
    used = set(ids_of(pools["U4"], "new_target_locker_id"))
    used |= set(ids_of(pools["C2"], "source_locker_id")) | set(
        ids_of(pools["C2"], "target_locker_id")
    )
    assert not used & reserved_lockers


def test_new_ids_follow_the_dataset_and_do_not_overlap(t, pools):
    blocks = {  # scenario → (table, key, ids per call)
        "C1": ("customers", "customer_id", 1),
        "C2": ("shipments", "shipment_id", 1),
        "C3": ("gps_positions", "first_id", 10_000),
        "C4": ("gps_positions", "gps_id", 1),
        "C5": ("routes", "route_id", 1),
        "C6": ("lockers", "locker_id", 1),
        "U5": ("tariffs", "tariff_id", 1),
    }
    ranges: dict[str, list[tuple[int, int]]] = {}
    for scenario, (table, key, n) in blocks.items():
        ranges.setdefault(table, []).extend((p[key], p[key] + n) for p in pools[scenario])
    events = [
        ("C2", "event_id", 1),
        ("U1", "event_id", 1),
        ("U4", "event_id", 1),
        ("U2", "first_event_id", 1000),
        ("U6", "first_event_id", 1000),
    ]
    for scenario, key, n in events:
        ranges.setdefault("tracking_events", []).extend(
            (p[key], p[key] + n) for p in pools[scenario]
        )
    for table, spans in ranges.items():
        spans.sort()
        assert spans[0][0] > t[table].height, table
        assert all(a[1] <= b[0] for a, b in zip(spans, spans[1:], strict=False)), table


def test_expand_gps_batch(pools):
    p = pools["C3"][0]
    rows = expand_gps_batch(p)
    assert len(rows) == 10_000
    assert [r["id"] for r in rows] == list(range(p["first_id"], p["first_id"] + 10_000))
    assert {r["vehicle_id"] for r in rows} == set(p["vehicle_ids"])


# --- seeder requirements (test-scenarios.md §8) -------------------------------


def shipments_by(t, column: str, values: list) -> pl.DataFrame:
    return t["shipments"].filter(pl.col(column).is_in(values))


def test_states_for_single_shipment_scenarios(t, pools):
    events_per_shipment = t["tracking_events"].group_by("shipment_id").len()
    d1 = shipments_by(t, "tracking_number", ids_of(pools["D1"], "tracking_number"))
    assert (d1["status"] == "CREATED").all()
    assert (
        events_per_shipment.filter(pl.col("shipment_id").is_in(d1["id"].implode()))["len"].max()
        == 1
    )
    u1 = shipments_by(t, "tracking_number", ids_of(pools["U1"], "tracking_number"))
    assert (u1["status"] == "COLLECTED").all()
    u4 = shipments_by(t, "tracking_number", ids_of(pools["U4"], "tracking_number"))
    assert (u4["status"] == "IN_HUB").all()


def test_states_for_lockers(t, pools):
    shipments = t["shipments"]
    d6 = ids_of(pools["D6"], "locker_id")
    assert not shipments["source_locker_id"].is_in(d6).any()
    assert not shipments["target_locker_id"].is_in(d6).any()
    assert set(t["compartments"].filter(pl.col("locker_id").is_in(d6))["locker_id"]) == set(d6)
    assert set(t["route_stops"].filter(pl.col("locker_id").is_in(d6))["locker_id"]) == set(d6)

    u6 = ids_of(pools["U6"], "locker_id")
    assert (t["lockers"].filter(pl.col("id").is_in(u6))["status"] == "ACTIVE").all()
    pending = shipments.filter(
        pl.col("target_locker_id").is_in(u6),
        pl.col("status").is_in(["CREATED", "DROPPED_OFF", "COLLECTED", "IN_HUB"]),
    )
    assert pending.group_by("target_locker_id").len()["len"].min() >= 5
    assert pending["target_locker_id"].n_unique() == len(u6)


def test_states_for_routes(t, pools):
    routes = t["routes"]
    u2 = routes.filter(pl.col("id").is_in(ids_of(pools["U2"], "route_id")))
    assert (u2["status"] == "IN_PROGRESS").all()
    on_route = shipments_by(t, "route_id", u2["id"].to_list())
    assert (on_route["status"] == "OUT_FOR_DELIVERY").all()
    per_route = on_route.group_by("route_id").len()["len"]
    assert per_route.len() == u2.height and per_route.min() >= 100 and per_route.max() <= 300

    drivers, vehicles = t["drivers"], t["vehicles"]
    for p in pools["U3"]:
        route = routes.filter(id=p["route_id"]).row(0, named=True)
        assert route["status"] == "PLANNED"
        same_day = routes.filter(depot_id=route["depot_id"], route_date=route["route_date"])
        assert p["driver_id"] not in same_day["driver_id"]
        assert p["vehicle_id"] not in same_day["vehicle_id"]
        driver = drivers.filter(id=p["driver_id"]).row(0, named=True)
        vehicle = vehicles.filter(id=p["vehicle_id"]).row(0, named=True)
        assert driver["status"] == vehicle["status"] == "ACTIVE"
        assert driver["depot_id"] == vehicle["depot_id"] == route["depot_id"]

    # C5: no route on that day, and shipments waiting in the depot's lockers
    for p in pools["C5"]:
        day = date.fromisoformat(p["route_date"])
        assert routes.filter(depot_id=p["depot_id"], route_date=day).height == 0
    waiting = (
        t["shipments"]
        .filter(status="DROPPED_OFF")
        .join(t["lockers"], left_on="source_locker_id", right_on="id")
    )
    assert waiting["depot_id"].n_unique() == 25


def test_states_for_customers_and_vehicles(t, pools):
    d4 = ids_of(pools["D4"], "customer_id")
    customers = t["customers"].filter(pl.col("id").is_in(d4))
    assert (customers["customer_type"] == "INDIVIDUAL").all()
    counts = shipments_by(t, "sender_id", d4).group_by("sender_id").len()["len"]
    assert counts.len() == len(d4) and counts.min() >= 10 and counts.max() <= 50

    d5 = ids_of(pools["D5"], "vehicle_id")
    assert (t["vehicles"].filter(pl.col("id").is_in(d5))["status"] == "RETIRED").all()
    assert set(t["gps_positions"].filter(pl.col("vehicle_id").is_in(d5))["vehicle_id"]) == set(d5)
    past = t["routes"].filter(pl.col("vehicle_id").is_in(d5), pl.col("route_date") < TODAY)
    assert set(past["vehicle_id"]) == set(d5)
    current = t["routes"].filter(pl.col("vehicle_id").is_in(d5), pl.col("route_date") >= TODAY)
    assert current.height == 0


def test_history_for_reports_and_purges(t, pools):
    picked_up = t["shipments"].filter(status="PICKED_UP")
    months = picked_up["updated_at"].dt.strftime("%Y-%m").n_unique()
    assert months >= 12

    gps_times = t["gps_positions"]["recorded_at"]
    shipments_done = picked_up["updated_at"]
    for scenario, times in (("D2", gps_times), ("D3", shipments_done)):
        cutoffs = [
            pl.Series([p["cutoff"]]).str.to_datetime()[0].replace(tzinfo=None)
            for p in pools[scenario]
        ]
        sizes = [
            ((times >= a) & (times < b)).sum() for a, b in zip(cutoffs, cutoffs[1:], strict=False)
        ]
        assert all(0 < n < 0.05 * len(times) for n in sizes), scenario


def test_scale_pools(out, t):
    """bench scale: more write parameter sets, valid transitions, fresh unique ids."""
    c4 = load_pool(out / "params" / "scale", "C4")
    u1 = load_pool(out / "params" / "scale", "U1")
    assert len(c4) == 1000
    assert len(ids_of(c4, "gps_id")) == len(set(ids_of(c4, "gps_id")))
    assert min(ids_of(c4, "gps_id")) > t["gps_positions"]["id"].max()

    nxt = {"DROPPED_OFF": "COLLECTED", "COLLECTED": "IN_HUB", "IN_HUB": "OUT_FOR_DELIVERY"}
    assert len(u1) == shipments_by(t, "status", list(nxt)).height  # every such shipment
    sets = pl.DataFrame(u1).join(t["shipments"], on="tracking_number")
    assert (sets["status"] == sets["expected_status"]).all()
    assert (sets["expected_status"].replace_strict(nxt) == sets["new_status"]).all()
    depot = dict(zip(t["lockers"]["id"], t["lockers"]["depot_id"], strict=True))
    hubs = set(t["facilities"].filter(facility_type="HUB")["id"])
    for s in sets.iter_rows(named=True):
        match s["new_status"]:
            case "COLLECTED":
                assert s["facility_id"] == depot[s["source_locker_id"]]
            case "IN_HUB":
                assert s["facility_id"] in hubs
            case "OUT_FOR_DELIVERY":
                assert s["facility_id"] == depot[s["target_locker_id"]]
    events = ids_of(u1, "event_id")
    assert len(events) == len(set(events)) and min(events) > t["tracking_events"]["id"].max()
