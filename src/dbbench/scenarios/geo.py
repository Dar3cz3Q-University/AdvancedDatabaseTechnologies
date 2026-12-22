"""Distances on one sphere in every engine, and the "nearest ACTIVE lockers with a FREE
compartment" query (R3, U6).

The engines measure distance on different earth models (PostGIS: spheroid or a sphere of
6,371,008.77 m, MariaDB: 6,370,986 m, Neo4j: 6,378,140 m, MongoDB: none without a 2dsphere
index). A locker near the radius, or two lockers at almost the same distance, would then give
different results. So every engine uses the great-circle distance on the PostGIS sphere:
PostGIS `use_spheroid => false`, MariaDB `ST_Distance_Sphere(…, radius)`, MongoDB and Neo4j the
haversine formula. Neo4j's `point.distance` (which can use the point index) only prefilters
with a margin; MongoDB prefilters with `$geoWithin` / `$centerSphere`, which works with and
without the index (`$geoNear` needs the index, so it would fail in the no_indexes phase).
"""

import math

EARTH_RADIUS_M = 6_371_008.7714  # PostGIS sphere: (2a + b) / 3 of WGS 84
NEO4J_MARGIN = 1.01  # point.distance uses a larger radius than EARTH_RADIUS_M
METERS_PER_DEGREE = 2 * math.pi * EARTH_RADIUS_M / 360


def wkt(longitude: float, latitude: float) -> str:
    return f"POINT({longitude!r} {latitude!r})"


def bounds(longitude: float, latitude: float, radius_m: float) -> tuple[float, ...]:
    """(west, south, east, north) around the circle, with a margin."""
    dlat = radius_m / METERS_PER_DEGREE * 1.05
    dlon = dlat / math.cos(math.radians(min(abs(latitude) + dlat, 89)))
    return longitude - dlon, latitude - dlat, longitude + dlon, latitude + dlat


def bounding_box(longitude: float, latitude: float, radius_m: float) -> str:
    """The bounds as a WKT polygon (MariaDB MBRContains prefilter)."""
    w, s, e, n = bounds(longitude, latitude, radius_m)
    return f"POLYGON(({w!r} {s!r}, {e!r} {s!r}, {e!r} {n!r}, {w!r} {n!r}, {w!r} {s!r}))"


def cypher_distance(a: str, b: str) -> str:
    """Haversine distance in meters between two WGS 84 point expressions."""
    return (
        f"2 * {EARTH_RADIUS_M} * asin(sqrt(haversin(radians({b}.latitude - {a}.latitude))"
        f" + cos(radians({a}.latitude)) * cos(radians({b}.latitude))"
        f" * haversin(radians({b}.longitude - {a}.longitude))))"
    )


def mongo_distance(coordinates: str, longitude: float, latitude: float) -> dict:
    """Aggregation expression: haversine distance in meters from a GeoJSON coordinates field
    ("$location.coordinates") to a fixed point."""
    lon1 = {"$degreesToRadians": {"$arrayElemAt": [coordinates, 0]}}
    lat1 = {"$degreesToRadians": {"$arrayElemAt": [coordinates, 1]}}
    lon2, lat2 = math.radians(longitude), math.radians(latitude)

    def sin2_half(x: dict) -> dict:
        return {"$pow": [{"$sin": {"$divide": [x, 2]}}, 2]}

    h = {
        "$add": [
            sin2_half({"$subtract": [lat1, lat2]}),
            {"$multiply": [{"$cos": lat1}, math.cos(lat2), sin2_half({"$subtract": [lon1, lon2]})]},
        ]
    }
    return {"$multiply": [2 * EARTH_RADIUS_M, {"$asin": {"$sqrt": h}}]}


# --- nearest lockers -----------------------------------------------------------
# Parameters: wkt, box (MariaDB), longitude, latitude, size_class, radius_m, limit, exclude_id.
# Rows: locker_id, code, distance_m, free_compartments; nearest first.

_FREE = """
    SELECT {what} FROM compartments c
    WHERE c.locker_id = l.id AND c.size_class = %(size_class)s AND c.status = 'FREE'"""

# KNN: ORDER BY location <-> point can use the GiST index
NEAREST_POSTGRES = f"""
SELECT l.id AS locker_id, l.code,
       ST_Distance(l.location, ST_GeogFromText(%(wkt)s), false) AS distance_m,
       ({_FREE.format(what="count(*)")}) AS free_compartments
FROM lockers l
WHERE l.status = 'ACTIVE' AND l.id <> %(exclude_id)s
  AND ST_DWithin(l.location, ST_GeogFromText(%(wkt)s), %(radius_m)s, false)
  AND EXISTS ({_FREE.format(what="1")})
ORDER BY l.location <-> ST_GeogFromText(%(wkt)s), l.id
LIMIT %(limit)s
"""

_SPHERE_MARIADB = (
    f"ST_Distance_Sphere(l.location, ST_GeomFromText(%(wkt)s, 4326), {EARTH_RADIUS_M})"
)
# bounding box first (can use the spatial index), then the exact distance
NEAREST_MARIADB = f"""
SELECT l.id AS locker_id, l.code, {_SPHERE_MARIADB} AS distance_m,
       ({_FREE.format(what="count(*)")}) AS free_compartments
FROM lockers l
WHERE MBRContains(ST_GeomFromText(%(box)s, 4326), l.location)
  AND l.status = 'ACTIVE' AND l.id <> %(exclude_id)s
  AND {_SPHERE_MARIADB} <= %(radius_m)s
  AND EXISTS ({_FREE.format(what="1")})
ORDER BY distance_m, l.id
LIMIT %(limit)s
"""

_FREE_NEO4J = "(l)-[:HAS_COMPARTMENT]->(:Compartment {sizeClass: $size_class, status: 'FREE'})"
NEAREST_NEO4J = f"""
WITH point({{longitude: $longitude, latitude: $latitude}}) AS origin
MATCH (l:Locker)
WHERE point.distance(l.location, origin) <= $radius_m * {NEO4J_MARGIN}
  AND l.status = 'ACTIVE' AND l.id <> $exclude_id
  AND EXISTS {{ {_FREE_NEO4J} }}
WITH l, {cypher_distance("l.location", "origin")} AS distance_m
WHERE distance_m <= $radius_m
RETURN l.id AS locker_id, l.code AS code, distance_m,
       COUNT {{ {_FREE_NEO4J} }} AS free_compartments
ORDER BY distance_m, locker_id
LIMIT $limit
"""


def nearest_params(
    longitude: float, latitude: float, size_class: str, radius_m: float, limit: int, exclude_id=0
) -> dict:
    return {
        "longitude": longitude,
        "latitude": latitude,
        "wkt": wkt(longitude, latitude),
        "box": bounding_box(longitude, latitude, radius_m),
        "size_class": size_class,
        "radius_m": radius_m,
        "limit": limit,
        "exclude_id": exclude_id,
    }


def nearest_mongo(q: dict) -> list[dict]:
    """Aggregation pipeline on `lockers` for nearest_params(…)."""
    lon, lat, size = q["longitude"], q["latitude"], q["size_class"]
    free = {"sizeClass": size, "status": "FREE"}
    return [
        {
            "$match": {
                "location": {
                    "$geoWithin": {"$centerSphere": [[lon, lat], q["radius_m"] / EARTH_RADIUS_M]}
                },
                "status": "ACTIVE",
                "_id": {"$ne": q["exclude_id"]},
                "compartments": {"$elemMatch": free},
            }
        },
        {"$addFields": {"distance_m": mongo_distance("$location.coordinates", lon, lat)}},
        {"$match": {"distance_m": {"$lte": q["radius_m"]}}},
        {"$sort": {"distance_m": 1, "_id": 1}},
        {"$limit": q["limit"]},
        {
            "$project": {
                "_id": 0,
                "locker_id": "$_id",
                "code": 1,
                "distance_m": 1,
                "free_compartments": {
                    "$size": {
                        "$filter": {
                            "input": "$compartments",
                            "cond": {
                                "$and": [
                                    {"$eq": ["$$this.sizeClass", size]},
                                    {"$eq": ["$$this.status", "FREE"]},
                                ]
                            },
                        }
                    }
                },
            }
        },
    ]
