-- Test-phase indexes ("with indexes") – db-design.md §3.5.
-- Every name starts with ix_: drop_indexes() removes exactly these.

CREATE INDEX ix_shipments_sender_created       ON shipments (sender_id, created_at);
CREATE INDEX ix_shipments_status_updated       ON shipments (status, updated_at);
CREATE INDEX ix_shipments_route                ON shipments (route_id);
CREATE INDEX ix_shipments_source_locker        ON shipments (source_locker_id);
CREATE INDEX ix_shipments_target_locker        ON shipments (target_locker_id);
CREATE INDEX ix_tracking_events_shipment_time  ON tracking_events (shipment_id, event_time);
CREATE INDEX ix_tracking_events_status_time    ON tracking_events (status, event_time);
CREATE INDEX ix_compartments_locker_size_status ON compartments (locker_id, size_class, status);
CREATE INDEX ix_lockers_depot                  ON lockers (depot_id);
CREATE INDEX ix_route_stops_locker             ON route_stops (locker_id);
CREATE INDEX ix_gps_positions_vehicle_time     ON gps_positions (vehicle_id, recorded_at);
CREATE INDEX ix_gps_positions_time             ON gps_positions (recorded_at);

-- Spatial (hypothesis variant C)
CREATE INDEX ix_lockers_location               ON lockers USING GIST (location);
CREATE INDEX ix_facilities_location            ON facilities USING GIST (location);
CREATE INDEX ix_gps_positions_location         ON gps_positions USING GIST (location);

-- Numeric coordinates (hypothesis variant B)
CREATE INDEX ix_lockers_lat_lon                ON lockers (latitude, longitude);
CREATE INDEX ix_gps_positions_lat_lon          ON gps_positions (latitude, longitude);
