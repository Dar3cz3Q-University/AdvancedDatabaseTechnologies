import heapq

from dbbench.model import Level, Op
from dbbench.scenarios.base import Rows, Scenario, sql_rows
from dbbench.scenarios.registry import register

# The longest optimal path between two depots in the facility network (world.py)
# is 6 hops; the recursive queries stop at 8 (tests/test_scenarios.py checks the margin).
MAX_HOPS = 8

# Paths from the source locker's depot; ends at the target locker's depot. Cycle check,
# depth limit, then the shortest by distance (ties: by facility sequence).
SELECT_POSTGRES = """
WITH RECURSIVE ends AS (
    SELECT (SELECT depot_id FROM lockers WHERE id = %(source_locker_id)s) AS source,
           (SELECT depot_id FROM lockers WHERE id = %(target_locker_id)s) AS target
), paths AS (
    SELECT c.to_facility_id AS node, ARRAY[c.from_facility_id, c.to_facility_id] AS path,
           c.distance_m AS distance_m, c.transit_time_s AS transit_time_s, 1 AS hops
    FROM facility_connections c JOIN ends ON c.from_facility_id = ends.source
    UNION ALL
    SELECT c.to_facility_id, p.path || c.to_facility_id, p.distance_m + c.distance_m,
           p.transit_time_s + c.transit_time_s, p.hops + 1
    FROM paths p
    JOIN facility_connections c ON c.from_facility_id = p.node
    CROSS JOIN ends
    WHERE c.to_facility_id <> ALL (p.path) AND p.hops < %(max_hops)s AND p.node <> ends.target
)
SELECT p.path AS facility_ids, p.distance_m, p.transit_time_s
FROM paths p JOIN ends ON p.node = ends.target
ORDER BY p.distance_m, p.path
LIMIT 1
"""

# no arrays: the path is a comma-separated string, the cycle check FIND_IN_SET
SELECT_MARIADB = """
WITH RECURSIVE ends AS (
    SELECT (SELECT depot_id FROM lockers WHERE id = %(source_locker_id)s) AS source,
           (SELECT depot_id FROM lockers WHERE id = %(target_locker_id)s) AS target
), paths AS (
    SELECT c.to_facility_id AS node,
           CAST(CONCAT(c.from_facility_id, ',', c.to_facility_id) AS CHAR(255)) AS path,
           c.distance_m AS distance_m, c.transit_time_s AS transit_time_s, 1 AS hops
    FROM facility_connections c JOIN ends ON c.from_facility_id = ends.source
    UNION ALL
    SELECT c.to_facility_id, CONCAT(p.path, ',', c.to_facility_id), p.distance_m + c.distance_m,
           p.transit_time_s + c.transit_time_s, p.hops + 1
    FROM paths p
    JOIN facility_connections c ON c.from_facility_id = p.node
    CROSS JOIN ends
    WHERE FIND_IN_SET(c.to_facility_id, p.path) = 0 AND p.hops < %(max_hops)s
      AND p.node <> ends.target
)
SELECT p.path AS facility_ids, p.distance_m, p.transit_time_s
FROM paths p JOIN ends ON p.node = ends.target
ORDER BY p.distance_m, p.path
LIMIT 1
"""

DIJKSTRA = """
MATCH (:Locker {id: $source_locker_id})-[:SERVED_BY]->(a:Facility)
MATCH (:Locker {id: $target_locker_id})-[:SERVED_BY]->(b:Facility)
CALL apoc.algo.dijkstra(a, b, 'CONNECTED_TO>', 'distanceM') YIELD path, weight
RETURN [n IN nodes(path) | n.id] AS facility_ids, toInteger(weight) AS distance_m,
       reduce(total = 0, r IN relationships(path) | total + r.transitTimeS) AS transit_time_s
"""

Edges = dict[int, list[tuple[int, int, int]]]  # from → [(to, distance_m, transit_time_s)]


def shortest_path(edges: Edges, source: int, target: int) -> dict | None:
    """Dijkstra; among equally long paths the smallest facility sequence (as the SQL)."""
    queue = [(0, [source], 0)]
    done = set()
    while queue:
        distance, path, transit = heapq.heappop(queue)
        node = path[-1]
        if node == target:
            return {"facility_ids": path, "distance_m": distance, "transit_time_s": transit}
        if node in done:
            continue
        done.add(node)
        for to, meters, seconds in edges.get(node, []):
            if to not in done:
                heapq.heappush(queue, (distance + meters, [*path, to], transit + seconds))
    return None


@register
class R5ShortestPath(Scenario):
    """test-scenarios.md R5: the minimum-distance route between the depots of two lockers in
    different regions, with the facility sequence, distance and transit time – a recursive
    query, $graphLookup + Dijkstra in the script (the model cannot weigh paths), or APOC
    Dijkstra."""

    id = "R5"
    op = Op.READ
    level = Level.ADVANCED
    title = "Shortest path between lockers"

    def setup(self, p: dict) -> dict:
        return {**p, "max_hops": MAX_HOPS}

    def postgres(self, db, p: dict) -> Rows:
        return sql_rows(db, SELECT_POSTGRES, p)

    def mariadb(self, db, p: dict) -> Rows:
        rows = sql_rows(db, SELECT_MARIADB, p)
        return [{**r, "facility_ids": [int(i) for i in r["facility_ids"].split(",")]} for r in rows]

    def mongo(self, db, p: dict) -> Rows:
        depots = {
            doc["_id"]: doc["depotId"]
            for doc in db["lockers"].find(
                {"_id": {"$in": [p["source_locker_id"], p["target_locker_id"]]}}, {"depotId": 1}
            )
        }
        source, target = depots[p["source_locker_id"]], depots[p["target_locker_id"]]
        found = db["facilities"].aggregate(
            [
                {"$match": {"_id": source}},
                {
                    "$graphLookup": {
                        "from": "facilities",
                        "startWith": "$connections.toFacilityId",
                        "connectFromField": "connections.toFacilityId",
                        "connectToField": "_id",
                        "as": "reachable",
                        "maxDepth": MAX_HOPS - 1,
                    }
                },
                {"$project": {"connections": 1, "reachable._id": 1, "reachable.connections": 1}},
            ]
        )
        edges: Edges = {}
        for doc in found:
            for facility in [doc, *doc["reachable"]]:
                edges[facility["_id"]] = [
                    (c["toFacilityId"], c["distanceM"], c["transitTimeS"])
                    for c in facility.get("connections", [])
                ]
        path = shortest_path(edges, source, target)
        return [path] if path else []

    def neo4j(self, db, p: dict) -> Rows:
        return db.run(DIJKSTRA, p)
