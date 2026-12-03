from dbbench.model import Engine, Level, Op
from dbbench.scenarios.base import Scenario, parse_times, sql_rows, sql_transaction
from dbbench.scenarios.registry import register

SIZES = ("S", "M", "L")
LOCKER_COLUMNS = (
    "id, code, depot_id, city, address, latitude, longitude, location, status, created_at"
)
LOCKER_VALUES = """(%(locker_id)s, %(code)s, %(depot_id)s, %(city)s, %(address)s, %(latitude)s,
        %(longitude)s, {point}, 'ACTIVE', %(created_at)s)"""
INSERT_LOCKER_POSTGRES = f"INSERT INTO lockers ({LOCKER_COLUMNS}) VALUES " + LOCKER_VALUES.format(
    point="ST_GeogFromText(%(wkt)s)"
)
INSERT_LOCKER_MARIADB = f"INSERT INTO lockers ({LOCKER_COLUMNS}) VALUES " + LOCKER_VALUES.format(
    point="ST_GeomFromText(%(wkt)s, 4326)"
)
# + one "(id, %(locker_id)s, 'S', 'FREE')" per compartment, built in setup()
INSERT_COMPARTMENTS = "INSERT INTO compartments (id, locker_id, size_class, status) VALUES "

CREATE = """
MATCH (d:Facility {id: $depot_id})
CREATE (l:Locker {id: $locker_id, code: $code, city: $city, address: $address,
    location: point({longitude: $longitude, latitude: $latitude}), status: 'ACTIVE',
    createdAt: $created_at})-[:SERVED_BY]->(d)
WITH l
UNWIND $compartments AS c
CREATE (l)-[:HAS_COMPARTMENT]->(:Compartment {id: c.id, sizeClass: c.size_class,
    status: 'FREE'})
"""

CHECK_LOCKER_SQL = """
SELECT id, code, depot_id, city, address, {x} AS longitude, {y} AS latitude, status,
       created_at
FROM lockers WHERE id = %(locker_id)s
"""
CHECK_COMPARTMENTS_SQL = """
SELECT id, size_class, status FROM compartments WHERE locker_id = %(locker_id)s ORDER BY id
"""
CHECK_LOCKER_NEO4J = """
MATCH (l:Locker {id: $locker_id})
OPTIONAL MATCH (l)-[:SERVED_BY]->(d:Facility)
RETURN l.id AS id, l.code AS code, d.id AS depot_id, l.city AS city, l.address AS address,
       l.location.longitude AS longitude, l.location.latitude AS latitude, l.status AS status,
       l.createdAt AS created_at
"""
CHECK_COMPARTMENTS_NEO4J = """
MATCH (:Locker {id: $locker_id})-[:HAS_COMPARTMENT]->(c:Compartment)
RETURN c.id AS id, c.sizeClass AS size_class, c.status AS status ORDER BY c.id
"""


@register
class C6AddLocker(Scenario):
    """test-scenarios.md C6: a locker with its compartments (24–38) in one transaction –
    1 + n rows, 1 document, or 1 + n nodes. Returns 1 + n in every engine."""

    id = "C6"
    op = Op.CREATE
    level = Level.MEDIUM
    title = "Add a locker with its compartments"

    def setup(self, p: dict) -> dict:
        p = parse_times(p, "created_at")
        p["wkt"] = f"POINT({p['longitude']!r} {p['latitude']!r})"
        sizes = [size for size in SIZES for _ in range(p["layout"][size])]
        first = p["first_compartment_id"]
        p["compartments"] = [{"id": first + i, "size_class": s} for i, s in enumerate(sizes)]
        p["insert_compartments"] = INSERT_COMPARTMENTS + ", ".join(
            f"({c['id']:d}, %(locker_id)s, '{c['size_class']}', 'FREE')" for c in p["compartments"]
        )
        return p

    def postgres(self, db, p: dict) -> int:
        return sql_transaction(db, [INSERT_LOCKER_POSTGRES, p["insert_compartments"]], p)

    def mariadb(self, db, p: dict) -> int:
        return sql_transaction(db, [INSERT_LOCKER_MARIADB, p["insert_compartments"]], p)

    def mongo(self, db, p: dict) -> int:
        compartments = [
            {"compartmentId": c["id"], "sizeClass": c["size_class"], "status": "FREE"}
            for c in p["compartments"]
        ]
        db["lockers"].insert_one(
            {
                "_id": p["locker_id"],
                "code": p["code"],
                "depotId": p["depot_id"],
                "city": p["city"],
                "address": p["address"],
                "status": "ACTIVE",
                "createdAt": p["created_at"],
                "compartments": compartments,
                "location": {"type": "Point", "coordinates": [p["longitude"], p["latitude"]]},
            }
        )
        return 1 + len(compartments)

    def neo4j(self, db, p: dict) -> int:
        return db.execute(CREATE, p).nodes_created

    def check(self, engine: Engine, db, p: dict) -> object:
        match engine:
            case Engine.POSTGRES | Engine.MARIADB:
                point = {"x": "ST_X(location)", "y": "ST_Y(location)"}
                if engine == Engine.POSTGRES:
                    point = {k: f"ST_{k.upper()}(location::geometry)" for k in point}
                locker = sql_rows(db, CHECK_LOCKER_SQL.format(**point), p)
                compartments = sql_rows(db, CHECK_COMPARTMENTS_SQL, p)
            case Engine.MONGO:
                doc = db["lockers"].find_one({"_id": p["locker_id"]})
                lon, lat = doc["location"]["coordinates"]
                locker = [
                    {
                        "id": doc["_id"],
                        "code": doc["code"],
                        "depot_id": doc["depotId"],
                        "city": doc["city"],
                        "address": doc["address"],
                        "longitude": lon,
                        "latitude": lat,
                        "status": doc["status"],
                        "created_at": doc["createdAt"],
                    }
                ]
                compartments = [
                    {"id": c["compartmentId"], "size_class": c["sizeClass"], "status": c["status"]}
                    for c in sorted(doc["compartments"], key=lambda c: c["compartmentId"])
                ]
            case Engine.NEO4J:
                locker = db.run(CHECK_LOCKER_NEO4J, p)
                compartments = db.run(CHECK_COMPARTMENTS_NEO4J, p)
        return {"locker": locker, "compartments": compartments}
