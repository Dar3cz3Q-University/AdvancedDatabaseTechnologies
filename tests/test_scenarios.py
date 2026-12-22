from datetime import UTC, datetime
from decimal import Decimal

import pytest
from bson.decimal128 import Decimal128
from neo4j.time import DateTime as Neo4jDateTime

from dbbench.datagen.params import load_pool
from dbbench.model import Level, Op
from dbbench.results import canonical, digest
from dbbench.scenarios.base import Scenario, snake_keys
from dbbench.scenarios.registry import register, scenarios


def test_pilots_are_registered_in_run_order():
    ids = [s.id for s in scenarios()]
    assert {"C1", "R1"} <= set(ids)
    ops = [list(Op).index(s.op) for s in scenarios()]
    assert ops == sorted(ops)  # reads, creates, updates, deletes


@pytest.mark.parametrize("scenario", scenarios(), ids=lambda s: s.id)
def test_pool_is_large_enough_and_every_set_prepares(scenario, dataset_dir):
    pool = load_pool(dataset_dir / "params", scenario.id)
    assert len(pool) >= scenario.pool_needed(runs=3)
    for params in pool:
        scenario.setup({k: v for k, v in params.items() if k != "id"})


def test_register_refuses_a_scenario_without_every_engine():
    class Incomplete(Scenario):
        id = "X9"
        op = Op.READ
        level = Level.EASY
        title = "missing engines"

        def postgres(self, db, p):
            return []

    with pytest.raises(TypeError, match="mariadb, mongo, neo4j"):
        register(Incomplete)


def test_same_value_from_every_driver_gives_the_same_digest():
    aware = datetime(2026, 12, 1, 12, 0, 5, tzinfo=UTC)
    naive = datetime(2026, 12, 1, 12, 0, 5)  # MariaDB DATETIME, MongoDB Date
    neo4j = Neo4jDateTime(2026, 12, 1, 12, 0, 5, tzinfo=UTC)
    rows = [
        [{"at": aware, "price": Decimal("12.99"), "company": None}],
        [{"at": naive, "price": Decimal128("12.99")}],
        [{"at": neo4j, "price": 12.99}],
    ]
    assert len({digest(r) for r in rows}) == 1
    assert canonical(aware) == "2026-12-01T12:00:05.000Z"
    assert digest([{"a": 1}]) != digest([{"a": 2}])


def test_snake_keys():
    doc = {"_id": 3, "customerType": "BUSINESS", "createdAt": 1}
    assert snake_keys(doc) == {"id": 3, "customer_type": "BUSINESS", "created_at": 1}


def test_shortest_paths_between_depots_fit_in_the_recursive_queries():
    """R5's recursive SQL stops at MAX_HOPS; every optimal depot-to-depot path must be shorter."""
    from dbbench.datagen import world
    from dbbench.scenarios.r5_shortest_path import MAX_HOPS, shortest_path

    all_facilities = world.facilities()
    edges: dict = {}
    for c in world.connections(all_facilities):
        edges.setdefault(c.from_id, []).append((c.to_id, c.distance_m, c.transit_time_s))
    depots = [f.id for f in all_facilities if f.facility_type == "DEPOT"]
    hops = [
        len(shortest_path(edges, a, b)["facility_ids"]) - 1
        for a in depots
        for b in depots
        if a != b
    ]
    assert max(hops) <= MAX_HOPS
