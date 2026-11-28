# Business Analysis – Transport Monitoring & Shipment Management System

This document describes the business domain of a courier / parcel delivery company and the features a system supporting it could offer. It is technology-agnostic. The system is not a commercial product, so the scope is selected primarily to satisfy the [project requirements](../requirements/requirements.md).

---

## 1. Domain Overview

### 1.1 How a parcel network works

```
Sender ──pickup──▶ Origin depot ──line haul──▶ Sorting hub(s) ──line haul──▶ Destination depot ──last mile──▶ Recipient
   │                                                                                                │
   └── drop-off at parcel locker / pickup point                         parcel locker / pickup point ┘
```

1. **Order** – the sender registers a shipment (online or via a business account), pays or is invoiced, and receives a tracking number and a label.
2. **First mile** – a courier picks the parcel up from the sender, or the sender drops it off at a parcel locker / pickup point.
3. **Origin depot** – parcels from a local area are collected, scanned and loaded onto trucks heading to sorting hubs.
4. **Line haul** – trucks transport parcels between hubs and depots on scheduled connections (often at night).
5. **Sorting hub** – parcels are sorted by destination region; a parcel may pass through more than one hub.
6. **Destination depot** – parcels are assigned to couriers' delivery routes for the day.
7. **Last mile** – a courier delivers the parcel to the recipient's address, or to a parcel locker / pickup point.
8. **Delivery / exception** – delivered with proof of delivery, or a failed attempt (recipient absent, wrong address, damage) → retry, redirect or return to sender.

Every scan and every handover generates a **tracking event**. Vehicles continuously report their **GPS position**. Both are high-volume data streams.

### 1.2 Glossary

| Term | Meaning |
|---|---|
| **Shipment** | A single order from a sender to a recipient; may consist of one or more parcels. |
| **Parcel** | A physical package with its own label, weight and dimensions. |
| **Tracking number** | Unique public identifier of a parcel/shipment. |
| **Tracking event** | A timestamped record of something that happened to a parcel (scan, status change, location). |
| **Hub** | Large sorting facility connecting regions. |
| **Depot** | Local facility serving a city / area; start and end point of courier routes. |
| **Parcel locker** | Automated self-service machine with compartments of different sizes. |
| **Pickup point (PUDO)** | Partner shop where parcels can be dropped off or collected. |
| **Line haul** | Transport between hubs/depots. |
| **First / last mile** | Pickup from the sender / delivery to the recipient. |
| **Route** | A planned sequence of stops for a vehicle on a given day. |
| **POD** | Proof of delivery – signature, photo, PIN code. |
| **COD** | Cash on delivery – recipient pays for the goods upon delivery. |
| **ETA** | Estimated time of arrival. |
| **SLA** | Promised delivery time for a service type (e.g. next day). |
| **Geofence** | Virtual boundary around a location; entering/leaving it triggers an event. |

---

## 2. Actors

| Actor | Description | Main goals |
|---|---|---|
| **Sender – individual** | Private person sending occasional parcels. | Create shipment, pay, track. |
| **Sender – business client** | Online shop or company sending many parcels. | Bulk shipment import, monthly invoices, reports, returns handling. |
| **Recipient** | Person receiving the parcel (may not have an account). | Track by number, choose delivery option, redirect to locker. |
| **Customer service agent** | Handles customer inquiries and complaints. | Search shipments, view history, register and resolve claims. |
| **Dispatcher** | Plans and supervises daily operations in a depot. | Build routes, assign vehicles and couriers, monitor fleet, react to delays. |
| **Courier / driver** | Picks up and delivers parcels. | View own route, update statuses, record POD and failed attempts. |
| **Hub / depot operator** | Works in a sorting facility. | Scan inbound/outbound parcels, load trucks. |
| **Administrator** | Manages the system. | Users, roles, facilities, tariffs, configuration. |
| **Manager / analyst** | Oversees business performance. | KPIs and reports. |

---

## 3. Functional Modules

Priority uses MoSCoW: **M** – must, **S** – should, **C** – could, **W** – won't (see [section 8](#8-recommended-mvp-scope)).

### 3.1 Customers & address book — M
- Register individual and business customers (company data, tax ID for businesses).
- Multiple addresses per customer (sender address, delivery addresses, billing address).
- Saved recipients ("address book") for frequent shipments.
- Customer status (active, blocked), contract/discount level for business clients.

### 3.2 Shipment ordering — M
- Create a shipment: sender, recipient, delivery address or target parcel locker.
- One or more parcels per shipment with weight and dimensions (size class: S / M / L / XL).
- Service type: standard, express, same-day; additional services: insurance, COD, fragile, Saturday delivery.
- Price calculation based on tariff (size, weight, service, distance zone, customer discount).
- Generate a unique tracking number and label.
- Bulk import of many shipments at once (business clients).
- Cancel a shipment before pickup.

### 3.3 Shipment lifecycle & tracking — M
- Status state machine:

  ```
  CREATED → PICKED_UP → IN_DEPOT → IN_TRANSIT → IN_HUB → … → OUT_FOR_DELIVERY → DELIVERED
                                                               │
                                                               └→ FAILED_ATTEMPT → (retry | REDIRECTED | RETURNED_TO_SENDER)
  CREATED → CANCELLED
  ```
- Every status change / scan stored as a tracking event (time, location/facility, actor, optional note).
- Public tracking by tracking number (no login required).
- Full event history of a parcel; current location and current status.
- Expected delivery date vs. SLA; flag delayed shipments.
- Lost parcel detection – no event for N days.

### 3.4 Logistics network — M
- Facilities: hubs, depots, parcel lockers, pickup points – with address, geographic location, opening hours, capacity.
- Parcel lockers: compartments of different sizes and their occupancy.
- Connections between facilities: distance, typical transit time, schedule (e.g. daily line haul at 22:00).
- Service areas: which depot serves which postal codes / region.

### 3.5 Routing — M
- Determine the path of a parcel through the network: origin depot → hub(s) → destination depot (shortest / fastest path).
- Alternative path if a facility or connection is unavailable.
- Last-mile route: a list of ordered stops (addresses / lockers) for a courier on a given day.
- Route progress: completed vs. remaining stops.
- *Route optimization (solving the vehicle routing problem) is out of scope – stops are ordered simply (e.g. by postal code or distance).*

### 3.6 Fleet & drivers — M
- Vehicles: registration number, type (van, truck), capacity (weight, volume), home depot, status (active, in service, retired).
- Drivers/couriers: personal data, license categories, home depot, employment status.
- Shifts / work schedule.
- Assignment of a vehicle and a driver to a route for a given day.
- Vehicle maintenance log — C.

### 3.7 Real-time vehicle monitoring — M
- Vehicles periodically report GPS position (location, speed, heading, timestamp).
- Current position of each vehicle on a "live" view (as data, not a rendered map).
- Position history / driven path of a vehicle for a given day.
- Vehicles within a given radius of a point (e.g. near an incident).
- Geofencing: automatic events when a vehicle arrives at / leaves a depot or hub.
- ETA for the next stops and delay detection (route behind schedule).
- Alerts: vehicle stationary too long, outside its service area — C.

### 3.8 Delivery — M
- Record delivery with proof of delivery (signature, photo, PIN code from a locker).
- Record failed attempt with reason (recipient absent, wrong address, refused, damaged).
- Redirect to a parcel locker or pickup point (by recipient or after failed attempt).
- Parcel locker: reserve compartment, deposit, collect with code, expiry of pickup window → return.
- COD: record amount collected — S.

### 3.9 Returns & complaints — S
- Return shipment linked to the original shipment (e-commerce returns).
- Complaint/claim: damaged, lost, delayed parcel; claim status (open, under review, accepted, rejected); compensation amount.
- Attachments/descriptions with variable structure (photos, damage description).

### 3.10 Billing — S
- Tariffs: price lists per service type, size class, weight range and zone; validity period.
- Invoices for business clients (monthly summary of shipments).
- Payments for individual shipments; payment status.
- *Real payment gateway integration is out of scope.*

### 3.11 Notifications — C
- Messages to recipients on key status changes (out for delivery, delivered, ready for pickup in locker).
- Notification log (channel, content, time, delivery status).
- *Actual sending of e-mail/SMS is out of scope – only stored records.*

### 3.12 Reporting & KPIs — S
- On-time delivery rate (vs. SLA) per period, depot, service type.
- Number of parcels processed per hub/depot per day.
- Courier performance: deliveries per day, failed attempt rate.
- Vehicle utilization: kilometres driven, load factor.
- Revenue per customer / service type.
- Complaint rate.

### 3.13 Users, roles & permissions — M
- User accounts linked to an actor (customer, courier, dispatcher, …).
- Roles and permissions, e.g.:
  - customer – only own shipments and invoices,
  - courier – only own route and parcels on it,
  - dispatcher – shipments, routes and vehicles of own depot,
  - customer service – read access to all shipments, write access to claims,
  - administrator – everything.
- Protection of personal data of recipients (name, phone, address) – masking for roles that do not need it, right to be forgotten (GDPR).
- Audit log of who changed what.

---

## 4. Out of Scope

- Real payment gateways, real e-mail/SMS sending.
- Customs and international shipping documents.
- Integration with external carriers or marketplaces.
- Mobile applications for couriers and customers (courier actions are simulated).
- Route optimization algorithms (VRP / TSP).
- Map rendering and real navigation.
- Physical warehouse management (shelf locations, conveyor control).

---

## 5. Mapping to Project Requirements

| Requirement | How the domain covers it |
|---|---|
| **≥10 relational tables** | Core entities: customers, addresses, shipments, parcels, tracking events, facilities, parcel lockers / compartments, facility connections, vehicles, drivers, routes, route stops, GPS positions, tariffs, invoices, payments, claims, users, roles (~18–20 tables). |
| **Large datasets (500k / 1M / 10M)** | Tracking events (~5–10 per parcel) and GPS positions (one every few seconds per vehicle) naturally reach 10M+ records; shipments/parcels reach 1M. |
| **≥2 data models** | Relational – customers, shipments, billing. Document – tracking events, GPS telemetry, variable parcel attributes, POD and claim details. Graph – logistics network of facilities and connections. |
| **Semi-structured data** (advanced) | Parcel attributes differ per service (dangerous goods, insurance, COD), POD metadata, claim attachments, raw telemetry payloads. |
| **Scalability tests** (advanced) | Many couriers sending GPS / status updates simultaneously; many recipients tracking parcels at the same time. |
| **Security analysis** (advanced) | Role-based access per actor (customer sees only own shipments, courier only own route), personal data protection and encryption of recipient contact data. |
| **Indexes & query plans** | Tracking number lookup, filtering by status and date range, customer's shipments, geographic queries (nearest locker, vehicles within radius), time-range queries on GPS data. |
| **Spatial capabilities** | Nearest parcel locker, vehicles within radius, geofence entry/exit, distance between facilities. |
| **24 CRUD scenarios** | See section 6. |
| **Research hypothesis** | See section 7. |

---

## 6. Candidate CRUD Scenarios

Business-level scenarios; at least 6 per operation will be selected for the tests.

### Create
| # | Scenario |
|---|---|
| C1 | Register a single shipment with its parcels. |
| C2 | Bulk import of shipments from a business client. |
| C3 | Append a tracking event (parcel scanned in a hub). |
| C4 | Record a GPS position of a vehicle. |
| C5 | Create a daily route with its ordered stops. |
| C6 | Register a complaint with a semi-structured description. |
| C7 | Generate a monthly invoice for a business client. |
| C8 | Add a new facility and its connections to the network. |

### Read
| # | Scenario |
|---|---|
| R1 | Track a parcel by tracking number (current status + full history). |
| R2 | List a customer's shipments in a date range with status filter. |
| R3 | List parcels currently located in a given hub. |
| R4 | Find the nearest available parcel lockers to a given location. |
| R5 | Find vehicles within a given radius of a point. |
| R6 | Retrieve a vehicle's GPS path for a given day. |
| R7 | Find the shortest / fastest path between two facilities in the network. |
| R8 | Calculate KPIs: on-time delivery rate per depot per month. |
| R9 | List delayed shipments (beyond SLA, not delivered). |

### Update
| # | Scenario |
|---|---|
| U1 | Change the status of a parcel (e.g. delivered with POD). |
| U2 | Bulk status update of all parcels loaded onto a truck. |
| U3 | Reassign a route to a different courier / vehicle. |
| U4 | Redirect a parcel to a parcel locker. |
| U5 | Update a vehicle's current position. |
| U6 | Recalculate prices after a tariff change. |
| U7 | Update a complaint status and compensation. |
| U8 | Mark a facility connection as unavailable. |

### Delete
| # | Scenario |
|---|---|
| D1 | Cancel (delete) a shipment before pickup. |
| D2 | Purge GPS positions older than N days. |
| D3 | Remove expired parcel locker reservations. |
| D4 | Delete / anonymize a customer and their personal data (GDPR). |
| D5 | Remove a retired vehicle and its history. |
| D6 | Archive (remove) delivered shipments older than N months. |
| D7 | Remove a facility from the network together with its connections. |

---

## 7. Research Hypothesis Candidates

One will be chosen and verified.

| # | Hypothesis |
|---|---|
| **HA** | A graph database outperforms relational databases on multi-hop path queries in the logistics network, and the advantage grows with network size and number of hops. |
| **HB** | A document database handles high-volume inserts of tracking events / GPS positions faster than relational databases. |
| **HC** | Spatial indexes significantly speed up proximity queries (nearest locker, vehicles within radius), and the gain grows with dataset size. |
| **H1** (course) | Indexes significantly improve `SELECT` performance at the cost of `INSERT` and `UPDATE` performance. |
| **H2** (course) | Performance differences between database engines grow as the number of records increases. |
| **H3** (course) | Denormalization improves read query performance (e.g. parcel tracking view) at the cost of data-modifying operations. |

---

## 8. Recommended MVP Scope

| Priority | Modules |
|---|---|
| **Must** | Customers & addresses, shipment ordering, lifecycle & tracking, logistics network, routing, fleet & drivers, vehicle monitoring (GPS), delivery, users & roles. |
| **Should** | Billing (tariffs, invoices, payments), returns & complaints, reporting & KPIs. |
| **Could** | Notifications log, vehicle maintenance log, advanced monitoring alerts, COD settlement. |
| **Won't** | Everything listed in [section 4](#4-out-of-scope). |

The "Must" set alone exercises all required data models, large-volume data, spatial queries and security roles. The "Should" items mainly add relational tables, reporting queries and semi-structured data.
