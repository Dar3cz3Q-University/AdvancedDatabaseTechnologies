import json

import pytest

from dbbench.scale import ScaleConfig, pool_for, run_scale, split
from dbbench.scenarios.registry import scenarios


def _scenario(scenario_id: str):
    return scenarios([scenario_id])[0]


def test_split_gives_every_client_its_own_parameter_sets():
    params = [{"id": i} for i in range(12)]
    clients = split(params, workers=3, warmup=1, calls=3)
    assert [([p["id"] for p in w], [p["id"] for p in m]) for w, m in clients] == [
        ([0], [1, 2, 3]),
        ([4], [5, 6, 7]),
        ([8], [9, 10, 11]),
    ]


def test_reads_repeat_their_pool_writes_need_unused_sets(dataset_dir):
    reads = pool_for(dataset_dir, _scenario("R1"), 250)
    assert len(reads) == 250 and reads[100] == reads[0]
    writes = pool_for(dataset_dir, _scenario("U1"), 300)  # the larger scale pool
    assert len({p["id"] for p in writes}) == 300
    with pytest.raises(ValueError, match="unused"):
        pool_for(dataset_dir, _scenario("C4"), 5000)


@pytest.mark.integration
def test_scale_session_on_a_database(adapter, dataset_dir, tmp_path):
    adapter.close()  # run_scale opens its own connections
    config = ScaleConfig(workers=[1, 2], calls=2, warmup=1, scenario_ids=["R1", "C4", "U1"])
    out = run_scale(adapter.engine, dataset_dir.name, dataset_dir.parent, tmp_path, config,
                    adapter.settings, log=lambda *_: None)  # fmt: skip
    calls = [json.loads(line) for line in (out / "measurements.jsonl").read_text().splitlines()]
    assert len(calls) == 3 * (1 + 2) * 2  # scenarios × clients over all N × calls
    assert all(c["status"] == "ok" for c in calls), [c for c in calls if c["status"] != "ok"]
    assert "finished_at" in json.loads((out / "meta.json").read_text())
