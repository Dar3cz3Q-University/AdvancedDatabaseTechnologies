import os

import pytest

from dbbench.config import Settings
from dbbench.datagen.generator import generate
from dbbench.datagen.spec import Size
from dbbench.engines import get_adapter
from dbbench.model import Engine

# Same shape as "small", but only 4 GPS positions per vehicle and day, so it runs in seconds.
TEST_SIZE = Size("test", shipments=50_000, vehicles_per_depot=4, gps_per_vehicle_day=4)
TEST_SEED = 7


@pytest.fixture(scope="session")
def dataset_dir(tmp_path_factory):
    """A generated dataset (CSV files, pools, manifest), shared by all tests."""
    directory = tmp_path_factory.mktemp("data") / TEST_SIZE.name
    generate(TEST_SIZE, TEST_SEED, directory)
    return directory


@pytest.fixture(params=list(Engine), ids=str)
def adapter(request):
    """A connected adapter; the test is skipped when the engine is not running – unless the
    engine is listed in DBBENCH_REQUIRE (comma-separated, used in CI): then it fails."""
    adapter = get_adapter(request.param, Settings())
    try:
        adapter.connect()
    except Exception as e:
        message = f"{request.param} not reachable: {type(e).__name__}: {e}"
        if request.param in os.environ.get("DBBENCH_REQUIRE", "").split(","):
            pytest.fail(message)
        pytest.skip(message)
    yield adapter
    adapter.close()
