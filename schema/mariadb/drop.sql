-- Drops every table of the schema (children before parents).
DROP TABLE IF EXISTS
    gps_positions, tracking_events, shipments, route_stops, routes, drivers, vehicles,
    compartments, lockers, facility_connections, facilities, tariffs, customers;
