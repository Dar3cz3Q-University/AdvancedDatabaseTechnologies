"""Dataset sizes, the simulated time line and the parameter pool sizes."""

import zlib
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

import numpy as np

from dbbench.datagen.world import CITIES

DEFAULT_SEED = 42

# "Now" of the dataset. Fixed, so the same seed always gives the same files.
END = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
END_TS = int(END.timestamp())
TODAY = END.date()
DAY_S = 86_400

HISTORY_DAYS = 540  # shipments are created during the 540 days before END
HISTORY_START_TS = END_TS - HISTORY_DAYS * DAY_S
GPS_DAYS = 50  # GPS positions cover the 50 full days before TODAY
PLANNED_DAYS = 14  # routes exist from TODAY - GPS_DAYS to TODAY + PLANNED_DAYS
SHIFT_START_S = 6 * 3600  # vehicles report from 06:00 to 16:00 UTC
SHIFT_S = 10 * 3600
ROUTE_START_S = 8 * 3600  # planned arrival = route date 08:00 + stop_order × 10 min
STOP_INTERVAL_S = 600


@dataclass(frozen=True)
class Size:
    """The size is named after the number of GPS positions (the largest table).
    Shipments are a tenth of that; the other tables follow from the shipments."""

    name: str
    shipments: int
    vehicles_per_depot: int
    gps_per_vehicle_day: int

    @property
    def customers(self) -> int:
        return self.shipments // 20

    @property
    def lockers(self) -> int:
        return self.shipments // 50

    @property
    def drivers_per_depot(self) -> int:
        return self.vehicles_per_depot + 1

    @property
    def routes_per_depot_day(self) -> int:
        return self.vehicles_per_depot // 2

    @property
    def gps_positions(self) -> int:
        return len(CITIES) * self.vehicles_per_depot * GPS_DAYS * self.gps_per_vehicle_day


SIZES = {
    s.name: s
    for s in [
        Size("small", shipments=50_000, vehicles_per_depot=4, gps_per_vehicle_day=100),
        Size("medium", shipments=100_000, vehicles_per_depot=4, gps_per_vehicle_day=200),
        Size("large", shipments=1_000_000, vehicles_per_depot=20, gps_per_vehicle_day=400),
    ]
}

# Parameter sets per scenario. Warm-up + runs × iterations of the runner must fit in the pool,
# because every call gets its own, unused parameter set.
POOL_SIZE = 100
POOL_SIZES = {
    "C3": 16,  # 10,000 positions each
    "D2": 8,  # one day of GPS positions each (2 %)
    "D3": 8,  # 10 days of picked-up shipments each (~2 %)
    "D5": 8,  # a retired vehicle with its whole GPS history
    "D6": 40,
    "U2": 16,  # 100–300 shipments each
    "U6": 40,
}


def pool_size(scenario: str) -> int:
    return POOL_SIZES.get(scenario, POOL_SIZE)


def rng(seed: int, name: str) -> np.random.Generator:
    """An independent random stream per table / pool: changing one does not shift the others."""
    return np.random.default_rng([seed, zlib.crc32(name.encode())])


def day_ts(d: date) -> int:
    return int(datetime(d.year, d.month, d.day, tzinfo=UTC).timestamp())


def iso(ts: int) -> str:
    return datetime.fromtimestamp(int(ts), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def gps_days() -> list[date]:
    return [TODAY - timedelta(days=GPS_DAYS - i) for i in range(GPS_DAYS)]
