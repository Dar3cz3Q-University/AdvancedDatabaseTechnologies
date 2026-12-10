from datetime import UTC, date, datetime, timedelta

from dbbench.model import Level, Op
from dbbench.scenarios.base import Rows, Scenario, sql_rows
from dbbench.scenarios.registry import register

SELECT = """
SELECT id, recorded_at, latitude, longitude, speed_mps, heading
FROM gps_positions
WHERE vehicle_id = %(vehicle_id)s AND recorded_at >= %(start)s AND recorded_at < %(end)s
ORDER BY recorded_at, id
"""

MATCH = """
MATCH (:Vehicle {id: $vehicle_id})-[:REPORTED]->(g:GpsPosition)
WHERE g.recordedAt >= $start AND g.recordedAt < $end
RETURN g.id AS id, g.recordedAt AS recorded_at, g.location.latitude AS latitude,
       g.location.longitude AS longitude, g.speedMps AS speed_mps, g.heading AS heading
ORDER BY g.recordedAt, g.id
"""


@register
class R4VehicleGpsPath(Scenario):
    """test-scenarios.md R4: the positions of one vehicle in one day, in time order – a range
    scan on (vehicle_id, recorded_at) over the largest table, or a traversal from the vehicle."""

    id = "R4"
    op = Op.READ
    level = Level.EASY
    title = "Vehicle GPS path for a day"

    def setup(self, p: dict) -> dict:
        start = datetime.combine(date.fromisoformat(p["date"]), datetime.min.time(), UTC)
        return {**p, "start": start, "end": start + timedelta(days=1)}

    def postgres(self, db, p: dict) -> Rows:
        return sql_rows(db, SELECT, p)

    mariadb = postgres

    def mongo(self, db, p: dict) -> Rows:
        cursor = db["gpsPositions"].find(
            {"vehicleId": p["vehicle_id"], "recordedAt": {"$gte": p["start"], "$lt": p["end"]}},
            {"recordedAt": 1, "location": 1, "speedMps": 1, "heading": 1},
            sort=[("recordedAt", 1), ("_id", 1)],
        )
        return [
            {
                "id": g["_id"],
                "recorded_at": g["recordedAt"],
                "latitude": g["location"]["coordinates"][1],
                "longitude": g["location"]["coordinates"][0],
                "speed_mps": g["speedMps"],
                "heading": g["heading"],
            }
            for g in cursor
        ]

    def neo4j(self, db, p: dict) -> Rows:
        return db.run(MATCH, p)
