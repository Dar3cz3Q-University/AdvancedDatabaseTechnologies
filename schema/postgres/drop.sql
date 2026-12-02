-- Drops every table of the schema (the postgis extension stays).
DROP TABLE IF EXISTS
    gps_positions, tracking_events, shipments, route_stops, routes, drivers, vehicles,
    compartments, lockers, facility_connections, facilities, tariffs, customers
    CASCADE;
