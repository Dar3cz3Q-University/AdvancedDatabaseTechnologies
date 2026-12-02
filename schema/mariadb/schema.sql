-- Relational schema (MariaDB) – docs/infra/db/db-design.md §3.
-- Contains only what is always present: tables, primary keys, UNIQUE, CHECK, foreign keys.
-- Test-phase indexes are in indexes.sql.
--
-- InnoDB requires an index on every foreign-key column and would create it implicitly.
-- They are declared explicitly (fk_*) where no other index starts with the column:
-- an implicit index can be silently replaced by a later ix_* index, which then
-- could not be dropped. The result is the same set of indexes InnoDB would create.

CREATE TABLE customers (
    id            BIGINT AUTO_INCREMENT PRIMARY KEY,
    customer_type VARCHAR(10)  NOT NULL CHECK (customer_type IN ('INDIVIDUAL', 'BUSINESS')),
    first_name    VARCHAR(100) NOT NULL,
    last_name     VARCHAR(100) NOT NULL,
    company_name  VARCHAR(200),
    email         VARCHAR(255) NOT NULL UNIQUE,
    phone         VARCHAR(20)  NOT NULL,
    created_at    DATETIME(3)  NOT NULL
);

CREATE TABLE tariffs (
    id         BIGINT AUTO_INCREMENT PRIMARY KEY,
    size_class VARCHAR(1)    NOT NULL CHECK (size_class IN ('S', 'M', 'L')),
    price      DECIMAL(10,2) NOT NULL CHECK (price > 0),
    valid_from DATE          NOT NULL,
    valid_to   DATE
);

CREATE TABLE facilities (
    id            BIGINT AUTO_INCREMENT PRIMARY KEY,
    code          VARCHAR(20)  NOT NULL UNIQUE,
    facility_type VARCHAR(10)  NOT NULL CHECK (facility_type IN ('DEPOT', 'HUB')),
    name          VARCHAR(100) NOT NULL,
    city          VARCHAR(100) NOT NULL,
    address       VARCHAR(255) NOT NULL,
    latitude      DOUBLE       NOT NULL,
    longitude     DOUBLE       NOT NULL,
    location      POINT        NOT NULL REF_SYSTEM_ID=4326
);

CREATE TABLE facility_connections (
    id               BIGINT AUTO_INCREMENT PRIMARY KEY,
    from_facility_id BIGINT NOT NULL,
    to_facility_id   BIGINT NOT NULL,
    distance_m       INT    NOT NULL,
    transit_time_s   INT    NOT NULL,
    UNIQUE (from_facility_id, to_facility_id),
    KEY fk_facility_connections_to (to_facility_id),
    FOREIGN KEY (from_facility_id) REFERENCES facilities (id) ON DELETE CASCADE,
    FOREIGN KEY (to_facility_id) REFERENCES facilities (id) ON DELETE CASCADE
);

CREATE TABLE lockers (
    id         BIGINT AUTO_INCREMENT PRIMARY KEY,
    code       VARCHAR(20)  NOT NULL UNIQUE,
    depot_id   BIGINT       NOT NULL,
    city       VARCHAR(100) NOT NULL,
    address    VARCHAR(255) NOT NULL,
    latitude   DOUBLE       NOT NULL,
    longitude  DOUBLE       NOT NULL,
    location   POINT        NOT NULL REF_SYSTEM_ID=4326,
    status     VARCHAR(10)  NOT NULL CHECK (status IN ('ACTIVE', 'INACTIVE')),
    created_at DATETIME(3)  NOT NULL,
    KEY fk_lockers_depot (depot_id),
    FOREIGN KEY (depot_id) REFERENCES facilities (id)
);

CREATE TABLE compartments (
    id         BIGINT AUTO_INCREMENT PRIMARY KEY,
    locker_id  BIGINT      NOT NULL,
    size_class VARCHAR(1)  NOT NULL CHECK (size_class IN ('S', 'M', 'L')),
    status     VARCHAR(10) NOT NULL CHECK (status IN ('FREE', 'OCCUPIED')),
    KEY fk_compartments_locker (locker_id),
    FOREIGN KEY (locker_id) REFERENCES lockers (id) ON DELETE CASCADE
);

CREATE TABLE vehicles (
    id                  BIGINT AUTO_INCREMENT PRIMARY KEY,
    registration_number VARCHAR(15) NOT NULL UNIQUE,
    vehicle_type        VARCHAR(10) NOT NULL CHECK (vehicle_type IN ('VAN', 'TRUCK')),
    capacity_parcels    INT         NOT NULL,
    depot_id            BIGINT      NOT NULL,
    status              VARCHAR(10) NOT NULL CHECK (status IN ('ACTIVE', 'IN_SERVICE', 'RETIRED')),
    KEY fk_vehicles_depot (depot_id),
    FOREIGN KEY (depot_id) REFERENCES facilities (id)
);

CREATE TABLE drivers (
    id             BIGINT AUTO_INCREMENT PRIMARY KEY,
    first_name     VARCHAR(100) NOT NULL,
    last_name      VARCHAR(100) NOT NULL,
    license_number VARCHAR(20)  NOT NULL UNIQUE,
    depot_id       BIGINT       NOT NULL,
    status         VARCHAR(10)  NOT NULL CHECK (status IN ('ACTIVE', 'INACTIVE')),
    KEY fk_drivers_depot (depot_id),
    FOREIGN KEY (depot_id) REFERENCES facilities (id)
);

CREATE TABLE routes (
    id         BIGINT AUTO_INCREMENT PRIMARY KEY,
    route_date DATE        NOT NULL,
    depot_id   BIGINT      NOT NULL,
    driver_id  BIGINT,
    vehicle_id BIGINT,
    status     VARCHAR(15) NOT NULL CHECK (status IN ('PLANNED', 'IN_PROGRESS', 'COMPLETED')),
    KEY fk_routes_depot (depot_id),
    KEY fk_routes_driver (driver_id),
    KEY fk_routes_vehicle (vehicle_id),
    FOREIGN KEY (depot_id) REFERENCES facilities (id),
    FOREIGN KEY (driver_id) REFERENCES drivers (id) ON DELETE SET NULL,
    FOREIGN KEY (vehicle_id) REFERENCES vehicles (id) ON DELETE SET NULL
);

CREATE TABLE route_stops (
    id              BIGINT AUTO_INCREMENT PRIMARY KEY,
    route_id        BIGINT      NOT NULL,
    locker_id       BIGINT      NOT NULL,
    stop_order      SMALLINT    NOT NULL,
    planned_arrival DATETIME(3) NOT NULL,
    actual_arrival  DATETIME(3),
    UNIQUE (route_id, stop_order),
    KEY fk_route_stops_locker (locker_id),
    FOREIGN KEY (route_id) REFERENCES routes (id) ON DELETE CASCADE,
    FOREIGN KEY (locker_id) REFERENCES lockers (id) ON DELETE CASCADE
);

CREATE TABLE shipments (
    id               BIGINT AUTO_INCREMENT PRIMARY KEY,
    tracking_number  VARCHAR(24)   NOT NULL UNIQUE,
    sender_id        BIGINT        NOT NULL,
    recipient_name   VARCHAR(200)  NOT NULL,
    recipient_phone  VARCHAR(20)   NOT NULL,
    recipient_email  VARCHAR(255),
    source_locker_id BIGINT        NOT NULL,
    target_locker_id BIGINT        NOT NULL,
    size_class       VARCHAR(1)    NOT NULL CHECK (size_class IN ('S', 'M', 'L')),
    tariff_id        BIGINT        NOT NULL,
    price            DECIMAL(10,2) NOT NULL,
    status           VARCHAR(20)   NOT NULL CHECK (status IN (
                         'CREATED', 'DROPPED_OFF', 'COLLECTED', 'IN_HUB', 'OUT_FOR_DELIVERY',
                         'READY_FOR_PICKUP', 'PICKED_UP', 'CANCELLED', 'EXPIRED', 'RETURNED')),
    route_id         BIGINT,
    created_at       DATETIME(3)   NOT NULL,
    updated_at       DATETIME(3)   NOT NULL,
    KEY fk_shipments_sender (sender_id),
    KEY fk_shipments_source_locker (source_locker_id),
    KEY fk_shipments_target_locker (target_locker_id),
    KEY fk_shipments_tariff (tariff_id),
    KEY fk_shipments_route (route_id),
    FOREIGN KEY (sender_id) REFERENCES customers (id) ON DELETE CASCADE,
    FOREIGN KEY (source_locker_id) REFERENCES lockers (id),
    FOREIGN KEY (target_locker_id) REFERENCES lockers (id),
    FOREIGN KEY (tariff_id) REFERENCES tariffs (id),
    FOREIGN KEY (route_id) REFERENCES routes (id) ON DELETE SET NULL
);

CREATE TABLE tracking_events (
    id          BIGINT AUTO_INCREMENT PRIMARY KEY,
    shipment_id BIGINT      NOT NULL,
    status      VARCHAR(20) NOT NULL CHECK (status IN (
                    'CREATED', 'DROPPED_OFF', 'COLLECTED', 'IN_HUB', 'OUT_FOR_DELIVERY',
                    'READY_FOR_PICKUP', 'PICKED_UP', 'CANCELLED', 'EXPIRED', 'RETURNED')),
    event_time  DATETIME(3) NOT NULL,
    facility_id BIGINT,
    locker_id   BIGINT,
    details     JSON,
    KEY fk_tracking_events_shipment (shipment_id),
    KEY fk_tracking_events_facility (facility_id),
    KEY fk_tracking_events_locker (locker_id),
    FOREIGN KEY (shipment_id) REFERENCES shipments (id) ON DELETE CASCADE,
    FOREIGN KEY (facility_id) REFERENCES facilities (id),
    FOREIGN KEY (locker_id) REFERENCES lockers (id)
);

CREATE TABLE gps_positions (
    id          BIGINT AUTO_INCREMENT PRIMARY KEY,
    vehicle_id  BIGINT       NOT NULL,
    recorded_at DATETIME(3)  NOT NULL,
    latitude    DOUBLE       NOT NULL,
    longitude   DOUBLE       NOT NULL,
    location    POINT        NOT NULL REF_SYSTEM_ID=4326,
    speed_mps   DECIMAL(5,2) NOT NULL,
    heading     SMALLINT     NOT NULL,
    telemetry   JSON,
    KEY fk_gps_positions_vehicle (vehicle_id),
    FOREIGN KEY (vehicle_id) REFERENCES vehicles (id) ON DELETE CASCADE
);
