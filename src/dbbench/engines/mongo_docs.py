"""MongoDB documents (db-design.md §4) built from the canonical CSV files.

Child tables are embedded: connections in facilities, compartments in lockers, stops in routes,
tracking events in shipments. Fields use camelCase, `id` becomes `_id`, points become GeoJSON,
JSON text becomes an embedded document, money becomes Decimal128. Null fields are left out.
"""

from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import polars as pl
from bson.decimal128 import Decimal128

from dbbench.datagen.files import read_table

BATCH = 10_000
MONEY = {"price"}

# SQL table → (collection, array field it is embedded in, or None)
TABLE_LOCATION = {
    "customers": ("customers", None),
    "tariffs": ("tariffs", None),
    "facilities": ("facilities", None),
    "facility_connections": ("facilities", "connections"),
    "lockers": ("lockers", None),
    "compartments": ("lockers", "compartments"),
    "vehicles": ("vehicles", None),
    "drivers": ("drivers", None),
    "routes": ("routes", None),
    "route_stops": ("routes", "stops"),
    "shipments": ("shipments", None),
    "tracking_events": ("shipments", "events"),
    "gps_positions": ("gpsPositions", None),
}


def camel(name: str) -> str:
    first, *rest = name.split("_")
    return first + "".join(part.title() for part in rest)


def _fields(frame: pl.DataFrame) -> pl.DataFrame:
    """camelCase names, `_id`, dates as UTC midnight (MongoDB has no date-only type)."""
    frame = frame.with_columns(pl.col(pl.Date).cast(pl.Datetime("us")).dt.replace_time_zone("UTC"))
    return frame.rename({c: "_id" if c == "id" else camel(c) for c in frame.columns})


def _geo(frame: pl.DataFrame) -> pl.DataFrame:
    """GeoJSON point in place of latitude / longitude / WKT location."""
    point = pl.struct(
        pl.lit("Point").alias("type"), pl.concat_list("longitude", "latitude").alias("coordinates")
    )
    return frame.with_columns(location=point).drop("latitude", "longitude")


def _embed(
    parent: pl.DataFrame, child: pl.DataFrame, key: str, field: str, child_id: str | None = None
) -> pl.DataFrame:
    """Child rows, without their foreign key, as an array of sub-documents in child id order.
    `child_id`: the name the child's id gets inside the sub-document (None: left out)."""
    child = child.sort("id")
    child = _fields(child.rename({"id": child_id}) if child_id else child.drop("id"))
    items = [c for c in child.columns if c != camel(key)]
    grouped = child.group_by(camel(key), maintain_order=True).agg(pl.struct(items).alias(field))
    return parent.join(grouped, left_on="id", right_on=camel(key), how="left").sort("id")


def collections(directory: Path) -> Iterator[tuple[str, pl.DataFrame]]:
    """(collection, frame with one row per document), in load order."""

    def read(table: str) -> pl.DataFrame:
        return read_table(directory, table)

    yield "customers", _fields(read("customers"))
    yield "tariffs", _fields(read("tariffs"))

    facilities = _embed(
        read("facilities"), read("facility_connections"), "from_facility_id", "connections"
    )
    yield "facilities", _fields(_geo(facilities))

    lockers = _embed(
        read("lockers"), read("compartments"), "locker_id", "compartments", "compartment_id"
    )
    yield "lockers", _fields(_geo(lockers))

    yield "vehicles", _fields(read("vehicles"))
    yield "drivers", _fields(read("drivers"))
    yield "routes", _fields(_embed(read("routes"), read("route_stops"), "route_id", "stops"))

    events = _json(read("tracking_events"), "details")
    shipments = _embed(read("shipments"), events, "shipment_id", "events")
    recipient = pl.struct(
        pl.col("recipient_name").alias("name"),
        pl.col("recipient_phone").alias("phone"),
        pl.col("recipient_email").alias("email"),
    )
    shipments = shipments.with_columns(recipient=recipient).drop(
        "recipient_name", "recipient_phone", "recipient_email"
    )
    yield "shipments", _fields(shipments)

    gps = _json(read("gps_positions"), "telemetry")
    yield "gpsPositions", _fields(_geo(gps))


def _json(frame: pl.DataFrame, column: str) -> pl.DataFrame:
    """JSON text → struct; keys missing in a row become null and are left out later."""
    return frame.with_columns(frame[column].str.json_decode(infer_schema_length=None))


def batches(frame: pl.DataFrame) -> Iterator[list[dict]]:
    for offset in range(0, frame.height, BATCH):
        yield [document(row) for row in frame.slice(offset, BATCH).to_dicts()]


def document(row: dict) -> dict:
    return {
        key: Decimal128(Decimal(f"{value:.2f}")) if key in MONEY else _compact(value)
        for key, value in row.items()
        if value is not None
    }


def _compact(value):
    if isinstance(value, dict):
        return {k: _compact(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [_compact(v) for v in value]
    return value
