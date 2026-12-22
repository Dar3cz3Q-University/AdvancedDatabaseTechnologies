// Test-phase indexes ("with indexes") – db-design.md §5.3.
// Every name starts with ix_: drop_indexes() removes exactly these.

CREATE RANGE INDEX ix_shipment_status_updated FOR (n:Shipment)      ON (n.status, n.updatedAt);
CREATE RANGE INDEX ix_shipment_created        FOR (n:Shipment)      ON (n.createdAt);
CREATE RANGE INDEX ix_tracking_event_time     FOR (n:TrackingEvent) ON (n.eventTime);
CREATE RANGE INDEX ix_gps_position_time       FOR (n:GpsPosition)   ON (n.recordedAt);
CREATE POINT INDEX ix_locker_location         FOR (n:Locker)        ON (n.location);
CREATE POINT INDEX ix_facility_location       FOR (n:Facility)      ON (n.location);
CREATE POINT INDEX ix_gps_position_location   FOR (n:GpsPosition)   ON (n.location);
