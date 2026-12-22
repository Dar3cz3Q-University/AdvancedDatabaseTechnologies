"""The files in data/<size>/: column types of every CSV and readers shared by the loaders."""

import json
from pathlib import Path

import polars as pl

ID, INT, TEXT, FLOAT = pl.Int64, pl.Int64, pl.String, pl.Float64
DATE, TIME = pl.Date, pl.Datetime("us")

# Tables in foreign-key order (parents first); columns in CSV order.
SCHEMA: dict[str, dict[str, pl.DataType]] = {
    "customers": {
        "id": ID, "customer_type": TEXT, "first_name": TEXT, "last_name": TEXT,
        "company_name": TEXT, "email": TEXT, "phone": TEXT, "created_at": TIME,
    },
    "tariffs": {
        "id": ID, "size_class": TEXT, "price": FLOAT, "valid_from": DATE, "valid_to": DATE,
    },
    "facilities": {
        "id": ID, "code": TEXT, "facility_type": TEXT, "name": TEXT, "city": TEXT,
        "address": TEXT, "latitude": FLOAT, "longitude": FLOAT, "location": TEXT,
    },
    "facility_connections": {
        "id": ID, "from_facility_id": ID, "to_facility_id": ID, "distance_m": INT,
        "transit_time_s": INT,
    },
    "lockers": {
        "id": ID, "code": TEXT, "depot_id": ID, "city": TEXT, "address": TEXT,
        "latitude": FLOAT, "longitude": FLOAT, "location": TEXT, "status": TEXT,
        "created_at": TIME,
    },
    "compartments": {"id": ID, "locker_id": ID, "size_class": TEXT, "status": TEXT},
    "vehicles": {
        "id": ID, "registration_number": TEXT, "vehicle_type": TEXT, "capacity_parcels": INT,
        "depot_id": ID, "status": TEXT,
    },
    "drivers": {
        "id": ID, "first_name": TEXT, "last_name": TEXT, "license_number": TEXT,
        "depot_id": ID, "status": TEXT,
    },
    "routes": {
        "id": ID, "route_date": DATE, "depot_id": ID, "driver_id": ID, "vehicle_id": ID,
        "status": TEXT,
    },
    "route_stops": {
        "id": ID, "route_id": ID, "locker_id": ID, "stop_order": INT, "planned_arrival": TIME,
        "actual_arrival": TIME,
    },
    "shipments": {
        "id": ID, "tracking_number": TEXT, "sender_id": ID, "recipient_name": TEXT,
        "recipient_phone": TEXT, "recipient_email": TEXT, "source_locker_id": ID,
        "target_locker_id": ID, "size_class": TEXT, "tariff_id": ID, "price": FLOAT,
        "status": TEXT, "route_id": ID, "created_at": TIME, "updated_at": TIME,
    },
    "tracking_events": {
        "id": ID, "shipment_id": ID, "status": TEXT, "event_time": TIME, "facility_id": ID,
        "locker_id": ID, "details": TEXT,
    },
    "gps_positions": {
        "id": ID, "vehicle_id": ID, "recorded_at": TIME, "latitude": FLOAT, "longitude": FLOAT,
        "location": TEXT, "speed_mps": FLOAT, "heading": INT, "telemetry": TEXT,
    },
}  # fmt: skip
TABLES = list(SCHEMA)


def csv_path(directory: Path, table: str) -> Path:
    return directory / f"{table}.csv"


def read_table(directory: Path, table: str) -> pl.DataFrame:
    """A table with its column types; timestamps are UTC-aware datetimes."""
    frame = pl.read_csv(csv_path(directory, table), schema=SCHEMA[table])
    return frame.with_columns(pl.col(pl.Datetime).dt.replace_time_zone("UTC"))


def read_manifest(directory: Path) -> dict:
    return json.loads((directory / "manifest.json").read_text())
