"""Cypher that loads one CSV table (as rows of `UNWIND $rows`) into the graph model
(db-design.md §5). Nodes are matched by `id` (uniqueness constraints from schema.cypher);
`FOREACH … CASE` creates a relationship only when the optional foreign key is set."""

POINT = "point({longitude: row.longitude, latitude: row.latitude})"


def _optional(var: str, label: str, key: str, rel: str, source: str) -> str:
    return (
        f" WITH {source}, row OPTIONAL MATCH ({var}:{label} {{id: row.{key}}})"
        f" FOREACH (_ IN CASE WHEN {var} IS NULL THEN [] ELSE [1] END |"
        f" CREATE ({source})-[:{rel}]->({var}))"
    )


LOAD = {
    "customers": """
        UNWIND $rows AS row
        CREATE (:Customer {id: row.id, customerType: row.customer_type,
            firstName: row.first_name, lastName: row.last_name, companyName: row.company_name,
            email: row.email, phone: row.phone, createdAt: row.created_at})""",
    "tariffs": """
        UNWIND $rows AS row
        CREATE (:Tariff {id: row.id, sizeClass: row.size_class, price: row.price,
            validFrom: row.valid_from, validTo: row.valid_to})""",
    "facilities": f"""
        UNWIND $rows AS row
        CREATE (f:Facility {{id: row.id, code: row.code, name: row.name, city: row.city,
            address: row.address, location: {POINT}}})
        FOREACH (_ IN CASE WHEN row.facility_type = 'DEPOT' THEN [1] ELSE [] END | SET f:Depot)
        FOREACH (_ IN CASE WHEN row.facility_type = 'HUB' THEN [1] ELSE [] END | SET f:Hub)""",
    "facility_connections": """
        UNWIND $rows AS row
        MATCH (a:Facility {id: row.from_facility_id})
        MATCH (b:Facility {id: row.to_facility_id})
        CREATE (a)-[:CONNECTED_TO {distanceM: row.distance_m,
            transitTimeS: row.transit_time_s}]->(b)""",
    "lockers": f"""
        UNWIND $rows AS row
        MATCH (d:Facility {{id: row.depot_id}})
        CREATE (:Locker {{id: row.id, code: row.code, city: row.city, address: row.address,
            location: {POINT}, status: row.status, createdAt: row.created_at}})
            -[:SERVED_BY]->(d)""",
    "compartments": """
        UNWIND $rows AS row
        MATCH (l:Locker {id: row.locker_id})
        CREATE (l)-[:HAS_COMPARTMENT]->(:Compartment {id: row.id, sizeClass: row.size_class,
            status: row.status})""",
    "vehicles": """
        UNWIND $rows AS row
        MATCH (d:Facility {id: row.depot_id})
        CREATE (:Vehicle {id: row.id, registrationNumber: row.registration_number,
            vehicleType: row.vehicle_type, capacityParcels: row.capacity_parcels,
            status: row.status})-[:BASED_AT]->(d)""",
    "drivers": """
        UNWIND $rows AS row
        MATCH (d:Facility {id: row.depot_id})
        CREATE (:Driver {id: row.id, firstName: row.first_name, lastName: row.last_name,
            licenseNumber: row.license_number, status: row.status})-[:BASED_AT]->(d)""",
    "routes": """
        UNWIND $rows AS row
        MATCH (d:Facility {id: row.depot_id})
        CREATE (r:Route {id: row.id, routeDate: row.route_date, status: row.status})
            -[:PLANNED_AT]->(d)"""
    + _optional("dr", "Driver", "driver_id", "DRIVEN_BY", "r")
    + _optional("v", "Vehicle", "vehicle_id", "USES", "r"),
    "route_stops": """
        UNWIND $rows AS row
        MATCH (r:Route {id: row.route_id})
        MATCH (l:Locker {id: row.locker_id})
        CREATE (r)-[:STOP {stopOrder: row.stop_order, plannedArrival: row.planned_arrival,
            actualArrival: row.actual_arrival}]->(l)""",
    "shipments": """
        UNWIND $rows AS row
        MATCH (c:Customer {id: row.sender_id})
        MATCH (a:Locker {id: row.source_locker_id})
        MATCH (b:Locker {id: row.target_locker_id})
        MATCH (t:Tariff {id: row.tariff_id})
        CREATE (s:Shipment {id: row.id, trackingNumber: row.tracking_number,
            recipientName: row.recipient_name, recipientPhone: row.recipient_phone,
            recipientEmail: row.recipient_email, sizeClass: row.size_class, price: row.price,
            status: row.status, createdAt: row.created_at, updatedAt: row.updated_at})
        CREATE (c)-[:SENT]->(s), (s)-[:FROM]->(a), (s)-[:TO]->(b), (s)-[:PRICED_BY]->(t)"""
    + _optional("r", "Route", "route_id", "ON_ROUTE", "s"),
    "tracking_events": """
        UNWIND $rows AS row
        MATCH (s:Shipment {id: row.shipment_id})
        CREATE (s)-[:HAS_EVENT]->(e:TrackingEvent {id: row.id, status: row.status,
            eventTime: row.event_time, details: row.details})"""
    + _optional("f", "Facility", "facility_id", "AT", "e")
    + _optional("l", "Locker", "locker_id", "AT", "e"),
    "gps_positions": f"""
        UNWIND $rows AS row
        MATCH (v:Vehicle {{id: row.vehicle_id}})
        CREATE (v)-[:REPORTED]->(:GpsPosition {{id: row.id, recordedAt: row.recorded_at,
            location: {POINT}, speedMps: row.speed_mps, heading: row.heading,
            telemetry: row.telemetry}})""",
}

# SQL table → node label, or relationship type for the tables that became relationships
NODE_LABEL = {
    "customers": "Customer", "tariffs": "Tariff", "facilities": "Facility", "lockers": "Locker",
    "compartments": "Compartment", "vehicles": "Vehicle", "drivers": "Driver", "routes": "Route",
    "shipments": "Shipment", "tracking_events": "TrackingEvent", "gps_positions": "GpsPosition",
}  # fmt: skip
RELATIONSHIP_TYPE = {"facility_connections": "CONNECTED_TO", "route_stops": "STOP"}
