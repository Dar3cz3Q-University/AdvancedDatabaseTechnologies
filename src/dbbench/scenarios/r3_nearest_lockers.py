from dbbench.model import Level, Op
from dbbench.scenarios.base import Rows, Scenario, sql_rows
from dbbench.scenarios.geo import (
    NEAREST_MARIADB,
    NEAREST_NEO4J,
    NEAREST_POSTGRES,
    nearest_mongo,
    nearest_params,
)
from dbbench.scenarios.registry import register


@register
class R3NearestLockers(Scenario):
    """test-scenarios.md R3: the 5 nearest ACTIVE lockers within 5 km with a FREE compartment
    of the size class, with the distance and the number of free compartments – KNN over a
    GiST index, a bounding box + sphere distance, $geoWithin + distance, or the point index."""

    id = "R3"
    op = Op.READ
    level = Level.ADVANCED
    title = "Nearest lockers with a free compartment"

    def setup(self, p: dict) -> dict:
        return nearest_params(
            p["longitude"], p["latitude"], p["size_class"], p["radius_m"], p["limit"]
        )

    def postgres(self, db, p: dict) -> Rows:
        return sql_rows(db, NEAREST_POSTGRES, p)

    def mariadb(self, db, p: dict) -> Rows:
        return sql_rows(db, NEAREST_MARIADB, p)

    def mongo(self, db, p: dict) -> Rows:
        return list(db["lockers"].aggregate(nearest_mongo(p)))

    def neo4j(self, db, p: dict) -> Rows:
        return db.run(NEAREST_NEO4J, p)

    def normalize(self, result: object) -> object:
        """Distances to 0.1 m: the formulas agree far closer, but not to the last bit."""
        return [{**row, "distance_m": round(row["distance_m"], 1)} for row in result]
