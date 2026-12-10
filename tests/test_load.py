import pytest
from bson.decimal128 import Decimal128

from dbbench.datagen.files import read_manifest
from dbbench.engines import mongo_docs


def test_mongo_documents_hold_every_row(dataset_dir):
    """Documents and embedded arrays add up to the row counts of the SQL tables."""
    expected = read_manifest(dataset_dir)["counts"]
    frames = dict(mongo_docs.collections(dataset_dir))
    for table, (collection, field) in mongo_docs.TABLE_LOCATION.items():
        frame = frames[collection]
        n = frame.height if field is None else frame[field].list.len().fill_null(0).sum()
        assert n == expected[table], table


def test_mongo_document_shape(dataset_dir):
    frames = dict(mongo_docs.collections(dataset_dir))

    def documents(collection):
        return [d for batch in mongo_docs.batches(frames[collection]) for d in batch]

    def has_none(value):
        if isinstance(value, dict):
            return any(v is None or has_none(v) for v in value.values())
        if isinstance(value, list):
            return any(has_none(v) for v in value)
        return False

    shipments = documents("shipments")
    assert not any(has_none(d) for d in shipments)
    assert isinstance(shipments[0]["price"], Decimal128)
    assert shipments[0]["events"][0]["status"] == "CREATED"
    assert set(shipments[0]["recipient"]) <= {"name", "phone", "email"}

    lockers = documents("lockers")
    assert lockers[0]["location"]["type"] == "Point"
    assert "latitude" not in lockers[0] and "depotId" in lockers[0]

    telemetry = [d["telemetry"] for d in documents("gpsPositions")]
    assert {"fuelLevel"} in [set(t) for t in telemetry]  # vans: no null temperature field
    assert {"fuelLevel", "cargoTemperatureC"} in [set(t) for t in telemetry]


@pytest.mark.integration
def test_seed_loads_every_row(adapter, dataset_dir):
    adapter.drop_schema()
    adapter.create_schema()
    times = adapter.load(dataset_dir)
    assert all(seconds >= 0 for seconds in times.values())
    assert adapter.counts() == read_manifest(dataset_dir)["counts"]
    adapter.drop_schema()
