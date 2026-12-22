"""Fixed geography: 25 cities with one depot each, 4 sorting hubs and the transport links.

The facility network does not grow with the dataset size (test-scenarios.md, R5).
"""

import math
from dataclasses import dataclass

EARTH_RADIUS_M = 6_371_000
ROAD_FACTOR = 1.25  # road distance / great-circle distance


@dataclass(frozen=True)
class City:
    code: str
    name: str
    lat: float
    lon: float
    weight: int  # population in thousands – share of lockers and parcels


CITIES = [
    City("WAW", "Warszawa", 52.2297, 21.0122, 1860),
    City("KRK", "Kraków", 50.0647, 19.9450, 800),
    City("WRO", "Wrocław", 51.1079, 17.0385, 670),
    City("LOD", "Łódź", 51.7592, 19.4560, 650),
    City("POZ", "Poznań", 52.4064, 16.9252, 540),
    City("GDN", "Gdańsk", 54.3520, 18.6466, 490),
    City("SZZ", "Szczecin", 53.4285, 14.5528, 390),
    City("BZG", "Bydgoszcz", 53.1235, 18.0084, 330),
    City("LUB", "Lublin", 51.2465, 22.5684, 330),
    City("BIA", "Białystok", 53.1325, 23.1688, 290),
    City("KTW", "Katowice", 50.2649, 19.0238, 280),
    City("GDY", "Gdynia", 54.5189, 18.5305, 240),
    City("CZW", "Częstochowa", 50.8118, 19.1203, 210),
    City("RDO", "Radom", 51.4027, 21.1471, 200),
    City("RZE", "Rzeszów", 50.0412, 21.9991, 200),
    City("TOR", "Toruń", 53.0138, 18.5984, 195),
    City("KIE", "Kielce", 50.8661, 20.6286, 185),
    City("GLI", "Gliwice", 50.2945, 18.6714, 175),
    City("OLS", "Olsztyn", 53.7784, 20.4801, 170),
    City("BBA", "Bielsko-Biała", 49.8224, 19.0444, 165),
    City("ZGR", "Zielona Góra", 51.9356, 15.5062, 140),
    City("OPO", "Opole", 50.6751, 17.9213, 125),
    City("ELB", "Elbląg", 54.1561, 19.4045, 115),
    City("PLO", "Płock", 52.5463, 19.7065, 115),
    City("KOS", "Koszalin", 54.1944, 16.1722, 105),
]
HUB_CITIES = ["WAW", "POZ", "KTW", "GDN"]
NEAREST_DEPOTS = 2  # each depot is linked with its 2 nearest depots

# A facility sits a few kilometres from the city centre (outskirts).
DEPOT_OFFSET = (0.02, -0.03)
HUB_OFFSET = (-0.06, 0.08)

ROAD_SPEED_MPS = 16.7  # 60 km/h
HUB_ROAD_SPEED_MPS = 22.2  # 80 km/h between hubs (motorways)


@dataclass(frozen=True)
class Facility:
    id: int
    code: str
    facility_type: str  # DEPOT / HUB
    city: City
    lat: float
    lon: float

    @property
    def name(self) -> str:
        kind = "Depot" if self.facility_type == "DEPOT" else "Sorting hub"
        return f"{kind} {self.city.name}"


@dataclass(frozen=True)
class Connection:
    from_id: int
    to_id: int
    distance_m: int
    transit_time_s: int


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(a))


def facilities() -> list[Facility]:
    """Depots first (ids 1–25, same order as CITIES), then hubs (ids 26–29)."""
    by_code = {c.code: c for c in CITIES}
    result = [
        Facility(i, f"DEP-{c.code}", "DEPOT", c, c.lat + DEPOT_OFFSET[0], c.lon + DEPOT_OFFSET[1])
        for i, c in enumerate(CITIES, start=1)
    ]
    for code in HUB_CITIES:
        c = by_code[code]
        result.append(
            Facility(
                len(result) + 1,
                f"HUB-{code}",
                "HUB",
                c,
                c.lat + HUB_OFFSET[0],
                c.lon + HUB_OFFSET[1],
            )
        )
    return result


def distance_m(a: Facility, b: Facility) -> float:
    return haversine_m(a.lat, a.lon, b.lat, b.lon)


def nearest_hub(depot: Facility, all_facilities: list[Facility]) -> Facility:
    hubs = [f for f in all_facilities if f.facility_type == "HUB"]
    return min(hubs, key=lambda h: (distance_m(depot, h), h.id))


def connections(all_facilities: list[Facility]) -> list[Connection]:
    """Directed links, one row per direction: depot ↔ nearest hub, depot ↔ 2 nearest depots,
    hub ↔ every other hub."""
    depots = [f for f in all_facilities if f.facility_type == "DEPOT"]
    hubs = [f for f in all_facilities if f.facility_type == "HUB"]
    pairs: set[tuple[int, int]] = set()
    for d in depots:
        pairs.add((d.id, nearest_hub(d, all_facilities).id))
        others = sorted((o for o in depots if o != d), key=lambda o: (distance_m(d, o), o.id))
        pairs.update((d.id, o.id) for o in others[:NEAREST_DEPOTS])
    pairs.update((a.id, b.id) for a in hubs for b in hubs if a != b)
    pairs |= {(b, a) for a, b in pairs}

    by_id = {f.id: f for f in all_facilities}
    result = []
    for a, b in sorted(pairs):
        meters = distance_m(by_id[a], by_id[b]) * ROAD_FACTOR
        both_hubs = by_id[a].facility_type == by_id[b].facility_type == "HUB"
        speed = HUB_ROAD_SPEED_MPS if both_hubs else ROAD_SPEED_MPS
        result.append(Connection(a, b, round(meters), round(meters / speed)))
    return result
