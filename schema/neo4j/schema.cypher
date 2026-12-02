// Graph model – docs/infra/db/db-design.md §5.3. Constraints that are always present
// (Community Edition: uniqueness only). Test-phase indexes are in indexes.cypher.

CREATE CONSTRAINT uk_customer_id        FOR (n:Customer)      REQUIRE n.id IS UNIQUE;
CREATE CONSTRAINT uk_customer_email     FOR (n:Customer)      REQUIRE n.email IS UNIQUE;
CREATE CONSTRAINT uk_tariff_id          FOR (n:Tariff)        REQUIRE n.id IS UNIQUE;
CREATE CONSTRAINT uk_facility_id        FOR (n:Facility)      REQUIRE n.id IS UNIQUE;
CREATE CONSTRAINT uk_facility_code      FOR (n:Facility)      REQUIRE n.code IS UNIQUE;
CREATE CONSTRAINT uk_locker_id          FOR (n:Locker)        REQUIRE n.id IS UNIQUE;
CREATE CONSTRAINT uk_locker_code        FOR (n:Locker)        REQUIRE n.code IS UNIQUE;
CREATE CONSTRAINT uk_compartment_id     FOR (n:Compartment)   REQUIRE n.id IS UNIQUE;
CREATE CONSTRAINT uk_shipment_id        FOR (n:Shipment)      REQUIRE n.id IS UNIQUE;
CREATE CONSTRAINT uk_shipment_tracking  FOR (n:Shipment)      REQUIRE n.trackingNumber IS UNIQUE;
CREATE CONSTRAINT uk_tracking_event_id  FOR (n:TrackingEvent) REQUIRE n.id IS UNIQUE;
CREATE CONSTRAINT uk_vehicle_id         FOR (n:Vehicle)       REQUIRE n.id IS UNIQUE;
CREATE CONSTRAINT uk_vehicle_registration FOR (n:Vehicle)     REQUIRE n.registrationNumber IS UNIQUE;
CREATE CONSTRAINT uk_driver_id          FOR (n:Driver)        REQUIRE n.id IS UNIQUE;
CREATE CONSTRAINT uk_driver_license     FOR (n:Driver)        REQUIRE n.licenseNumber IS UNIQUE;
CREATE CONSTRAINT uk_route_id           FOR (n:Route)         REQUIRE n.id IS UNIQUE;
CREATE CONSTRAINT uk_gps_position_id    FOR (n:GpsPosition)   REQUIRE n.id IS UNIQUE;
