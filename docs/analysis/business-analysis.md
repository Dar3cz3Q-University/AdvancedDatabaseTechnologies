# Business Analysis – Transport Monitoring & Shipment Management System

This document describes the business domain of a **locker-to-locker parcel delivery network**. It is technology-agnostic. The system is not a commercial product: there is no user-facing application, and the use cases are executed as test scenario scripts. The scope is therefore limited to what is needed to satisfy the [project requirements](../requirements/requirements.md).

---

## 1. Domain Overview

### 1.1 Service model

The company operates a network of **parcel lockers**. The only service is **locker → locker**.

```
Sender ─drop-off─▶ Source locker ─▶ Depot ─▶ Sorting hub(s) ─▶ Depot ─▶ Target locker ─pickup─▶ Recipient
```

1. The sender registers a shipment: parcel size, source locker, target locker, recipient contact. The price comes from the tariff.
2. The sender drops the parcel off at the source locker.
3. A courier collects parcels from lockers on their route and takes them to a depot.
4. Trucks carry parcels between depots and sorting hubs until they reach the destination depot.
5. A courier loads the parcel into the target locker.
6. The recipient collects the parcel. If it is not collected in time, it is returned to the sender.

Every status change is recorded as a **tracking event**. Vehicles continuously report their **GPS position**.

### 1.2 Glossary

| Term | Meaning |
|---|---|
| **Shipment** | A single parcel sent from a sender to a recipient. |
| **Tracking number** | Unique public identifier of a shipment. |
| **Tracking event** | A timestamped status change of a shipment, with location. |
| **Parcel locker** | Self-service machine with compartments of different sizes. |
| **Compartment** | Single box in a locker with a size class (S / M / L). |
| **Depot** | Local facility serving a group of lockers. |
| **Hub** | Large sorting facility connecting regions. |
| **Connection** | Transport link between two facilities (distance, transit time). |
| **Route** | Ordered list of lockers a courier services on a given day. |
| **Tariff** | Price per size class. |

---

## 2. Functional Scope

### 2.1 Customers
- Customer data: name, phone, e-mail, type (individual / business).

### 2.2 Shipments & tracking
- Shipment: sender, recipient contact, source and target locker, size class, price, tracking number, current status.
- Status flow:

  ```
  CREATED → DROPPED_OFF → COLLECTED → IN_HUB → OUT_FOR_DELIVERY → READY_FOR_PICKUP → PICKED_UP
  CREATED → CANCELLED
  READY_FOR_PICKUP → EXPIRED → RETURNED
  ```
- Tracking event history per shipment (status, time, facility or locker, optional event-specific details, e.g. redirect reason).
- Redirect to another target locker.

### 2.3 Network
- Lockers with geographic location, status (active / inactive) and compartments (size, free / occupied).
- Depots and hubs with geographic location.
- Each locker is served by one depot.
- Connections between depots and hubs (distance, transit time).

### 2.4 Fleet & routes
- Vehicles and drivers assigned to a depot.
- Daily courier routes: driver, vehicle, ordered list of lockers.

### 2.5 Vehicle monitoring
- GPS positions of vehicles (location, speed, timestamp, optional telemetry such as fuel level or temperature).

### 2.6 Pricing
- Tariff: price per size class with a validity period.

---

## 3. Out of Scope

- REST API, UI, mobile apps – use cases are executed as scripts.
- Users, logins, roles (unless chosen for the security analysis).
- Locker operations (drop-off / pickup codes, compartment reservations) – status changes are recorded directly.
- Door-to-door delivery, payments, invoices, notifications, returns handling, complaints.
- Route optimization, map rendering.

---

## 4. Mapping to Project Requirements

| Requirement | How the domain covers it |
|---|---|
| **≥10 relational tables** | customers, shipments, tracking events, lockers, compartments, facilities (depots / hubs), connections, vehicles, drivers, routes, route stops, GPS positions, tariffs (13 tables). |
| **Large datasets (500k / 1M / 10M)** | Shipments reach 1M; tracking events (~6 per shipment) and GPS positions reach 10M+. |
| **≥2 data models** | Relational – core entities. Document – shipment with embedded tracking history, GPS positions. Graph – network of lockers, depots and hubs with connections. |
| **Indexes & query plans** | Tracking number lookup, filtering by status and date range, geographic queries, time-range queries on GPS data. |
| **Advanced elements (≥2)** | Automation of tests and result generation (scripts), scalability tests (concurrent scripts), semi-structured data (event-specific tracking details, GPS telemetry). |
| **24 CRUD scenarios** | See section 5. |
| **Research hypothesis** | See section 6. |

---

## 5. Test Scenarios

6 scenarios per CRUD operation (24 in total). Difficulty levels (single entity vs. multiple entities) will be assigned later.

### Create
| # | Scenario |
|---|---|
| C1 | Register a new customer. |
| C2 | Register a shipment together with its first tracking event. |
| C3 | Append a tracking event to a shipment. |
| C4 | Record a GPS position of a vehicle. |
| C5 | Create a daily courier route with its ordered lockers. |
| C6 | Add a new locker with its compartments. |

### Read
| # | Scenario |
|---|---|
| R1 | Track a shipment by tracking number (current status + history). |
| R2 | List a customer's shipments in a date range with a status filter. |
| R3 | Find the nearest lockers with a free compartment of a given size. |
| R4 | Retrieve a vehicle's GPS path for a given day. |
| R5 | Find the shortest path between two lockers through the network. |
| R6 | Count shipments and average delivery time per depot per month. |

### Update
| # | Scenario |
|---|---|
| U1 | Change the status of a shipment (with a new tracking event). |
| U2 | Bulk status update of all shipments on a courier route. |
| U3 | Reassign a route to a different driver and vehicle. |
| U4 | Redirect a shipment to another locker. |
| U5 | Change tariff prices for a size class. |
| U6 | Mark a locker as inactive. |

### Delete
| # | Scenario |
|---|---|
| D1 | Cancel (delete) a shipment before drop-off. |
| D2 | Purge GPS positions older than N days. |
| D3 | Archive (delete) picked-up shipments older than N months with their tracking history. |
| D4 | Delete a customer with all their shipments. |
| D5 | Remove a retired vehicle with its GPS history. |
| D6 | Remove a locker (not used by any shipment) with its compartments and route stops. |

---

## 6. Research Hypothesis

> **H:** Storing coordinates as spatial types with a spatial index (PostgreSQL + PostGIS, MariaDB) significantly speeds up proximity READ queries compared with plain numeric latitude/longitude columns, and the gain grows with the dataset size.

### 6.1 Variants compared (in both PostgreSQL and MariaDB)

| Variant | Storage | Index |
|---|---|---|
| **A – naive** | latitude / longitude as numbers, distance computed with a formula in the query | none |
| **B – numeric + B-tree** | latitude / longitude as numbers, bounding-box prefilter before the distance check | B-tree on (latitude, longitude) |
| **C – spatial** | spatial point type | spatial index (PostGIS GiST, MariaDB SPATIAL) |

Variant B is the fair baseline – it separates the effect of the spatial index from the effect of indexing in general.

### 6.2 Queries

| # | Query |
|---|---|
| Q1 | GPS positions within radius R of a point (small, medium and large R). |
| Q2 | GPS positions within an area in a given time window. |
| Q3 | N nearest GPS positions / lockers to a point (see R3). |

### 6.3 Data and method

- GPS positions dataset: 500,000 / 1,000,000 / 10,000,000 records.
- Each query × variant × dataset size × DBMS measured at least 3 times; the average is reported.
- `EXPLAIN` used to confirm which index is actually used.
- Write cost measured as a side effect: insert time of GPS positions with and without the spatial index.
- Results also checked for correctness – all variants must return the same rows.

### 6.4 Acceptance criteria (proposed)

The hypothesis is **confirmed** if, at 1,000,000 records and above, variant C is:
- at least **10×** faster than variant A, and
- faster than variant B,

for small and medium radius queries (Q1, Q2) and nearest-neighbour queries (Q3), and the C/A ratio increases from 500k to 10M records.

### 6.5 Expected limitations

- **Large radius** – when a query returns most of the table, an index brings little or no gain.
- **Nearest-neighbour queries in MariaDB** – MariaDB cannot use the spatial index to order by distance (PostGIS can), so a bounding-box prefilter is needed; the gain may be smaller.
- **Geographic distance in MariaDB** – spherical distance support is weaker than in PostGIS; results must be checked for correctness, not only speed.
- **Insert cost** – a spatial index is expected to slow down GPS position inserts.
