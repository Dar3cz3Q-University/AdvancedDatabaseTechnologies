# Test Scenarios

The 24 CRUD test scenarios (6 per operation), grouped by difficulty level. The domain is described in [business-analysis.md](../analysis/business-analysis.md). Schemas and indexes are in [db-design.md](../infra/db/db-design.md).

Scenario IDs match the business analysis, so the index tables in db-design still apply. Changes to the original list are listed in [section 7](#7-changes-to-the-business-analysis-list).

---

## 1. Difficulty Levels

| Level | Scope of data | Typical operations |
|---|---|---|
| **Easy** | One entity found by its key (optionally with the child rows it owns), or one simple indexed predicate on one entity type. | Single insert / update / delete, point lookup, simple range on one table. |
| **Medium** | Several related entity types, or a bounded set of records belonging to one owner (one customer, one depot, one vehicle). | Joins / embedded documents / relationship traversal, filter + sort + limit, short multi-statement transaction, bounded cascade. |
| **Advanced** | Large sets of records or a capability specific to a data model. | Bulk set-based writes, geospatial search, graph path finding, multi-step business transactions that read and write many entities, large cascades. |

The level describes how **logically** complex the operation is, not how fast it runs. An Easy scenario can still be expensive without the right index (see D6).

The difficulty levels are separate from the **dataset sizes** (small / medium / large = 500k / 1M / 10M GPS positions, with 50k / 100k / 1M shipments; see the [architecture](../test-app/architecture.md#33-data-generator-and-loaders-datagen)). Each scenario runs on every dataset size.

---

## 2. Overview

| | Easy | Medium | Advanced |
|---|---|---|---|
| **Create** | C1 Register customer<br>C4 Record GPS position | C2 Register shipment with first event<br>C6 Add locker with compartments | C3 Bulk import of GPS positions<br>C5 Create daily courier route |
| **Read** | R1 Track shipment<br>R4 Vehicle GPS path for a day | R2 Customer's shipments (filter, sort, page)<br>R6 Depot monthly delivery report | R3 Nearest lockers with free compartment<br>R5 Shortest path between lockers |
| **Update** | U3 Reassign route driver & vehicle<br>U5 Change tariff price | U1 Change shipment status<br>U4 Redirect shipment | U2 Bulk status update on a route<br>U6 Deactivate locker & redirect its shipments |
| **Delete** | D1 Cancel shipment<br>D6 Remove unused locker | D4 Delete customer with shipments<br>D5 Remove retired vehicle with GPS history | D2 Purge old GPS positions<br>D3 Archive old picked-up shipments |

There are 2 scenarios per operation and level, so results can be compared both by operation and by level.

---

## 3. Execution Rules

- **Parameters**: values (tracking numbers, ids, points, dates) are drawn from the seeded dataset with a fixed random seed. Identifiers are the same in all four DBMS, so every engine gets the same parameters.
- **Matrix**: each scenario runs for 4 DBMS × 3 dataset sizes × {without indexes, with indexes} × at least 3 runs. The average is reported.
- **Same starting state**: every run of a scenario that changes data starts from the same dataset state. How the state is restored (re-seed or snapshot) and how time is measured will be defined in the test architecture document.
- **Correctness**: every engine must return the same result (rows / counts), not only finish in some time.
- **Large deletes and updates** (D2, D3, and D5 at the large size) run in batches of 10,000 in **all** engines. Neo4j needs batching (`CALL { … } IN TRANSACTIONS`) to stay within heap, so the same batch size is used everywhere to keep the comparison fair.

---

## 4. Easy Scenarios

### C1 – Register a new customer
- **Input**: customer data (type, name, optional company, unique e-mail, phone).
- **Operation**: 1 insert.
- **SQL**: `INSERT INTO customers`. **MongoDB**: `insertOne`. **Neo4j**: `CREATE (:Customer {…})`.
- **What it shows**: the basic cost of writing one record, including maintenance of the unique `email` index / constraint.

### C4 – Record a GPS position
- **Input**: vehicle id, timestamp, longitude / latitude, speed, heading, telemetry JSON.
- **Operation**: 1 insert. The row stores both numeric coordinates and a spatial point.
- **SQL**: `INSERT INTO gps_positions` with `location` built from lon / lat. **MongoDB**: `insertOne` with a GeoJSON point and an embedded `telemetry` document. **Neo4j**: `MATCH (v:Vehicle)` + `CREATE (v)-[:REPORTED]->(:GpsPosition)`, i.e. a node and a relationship.
- **What it shows**: the most frequent write in the system. Compares the per-row cost with and without the time / spatial indexes (the insert-cost part of the hypothesis).

### R1 – Track a shipment
- **Input**: an existing tracking number.
- **Operation**: find the shipment by its unique key and return its tracking events sorted by time.
- **SQL**: `shipments JOIN tracking_events … ORDER BY event_time`. **MongoDB**: `findOne({trackingNumber})`, with events embedded. **Neo4j**: `MATCH (s:Shipment {trackingNumber})-[:HAS_EVENT]->(e) … ORDER BY e.eventTime`.
- **Indexes**: unique `tracking_number`; `tracking_events (shipment_id, event_time)`.
- **What it shows**: the most common read, done three ways: a join, one embedded document, or a relationship traversal.

### R4 – Vehicle GPS path for a day
- **Input**: vehicle id, date.
- **Operation**: positions of one vehicle within `[day, day + 1)`, ordered by time (hundreds to thousands of rows).
- **SQL / MongoDB**: range on `(vehicle_id, recorded_at)` + sort. **Neo4j**: traverse `REPORTED` from the vehicle, or use the `recordedAt` range index (the query planner decides).
- **Indexes**: `gps_positions (vehicle_id, recorded_at)`.
- **What it shows**: a range scan on a composite index over the largest table. The time grows with the dataset size only when there is no index.

### U3 – Reassign a route to another driver and vehicle
- **Input**: route id (status `PLANNED`), new driver id, new vehicle id.
- **Operation**: update two foreign keys of one route.
- **SQL**: `UPDATE routes SET driver_id, vehicle_id WHERE id = ? AND status = 'PLANNED'`. **MongoDB**: `updateOne` + `$set`. **Neo4j**: delete the old `DRIVEN_BY` / `USES` relationships and create new ones.
- **What it shows**: the same business change costs one column update in SQL and MongoDB but means rewiring relationships in a graph.

### U5 – Change a tariff price
- **Input**: size class, new price, effective date.
- **Operation**: close the current tariff (`valid_to = date − 1`) and insert a new one in one transaction. Existing shipments keep their stored price.
- **SQL / MongoDB / Neo4j**: update + insert on a very small table / collection / label.
- **What it shows**: the minimum cost of a short two-statement transaction. Its time should not depend on the dataset size (a reference point).

### D1 – Cancel a shipment before drop-off
- **Input**: tracking number of a shipment in status `CREATED`.
- **Operation**: delete the shipment only if its status is still `CREATED`. Its single `CREATED` event goes with it.
- **SQL**: `DELETE … WHERE tracking_number = ? AND status = 'CREATED'`; `ON DELETE CASCADE` removes the events. **MongoDB**: `deleteOne` (events are embedded). **Neo4j**: `DETACH DELETE` the shipment and its event nodes.
- **What it shows**: a delete with a condition, plus the smallest possible cascade.

### D6 – Remove an unused locker
- **Input**: id of a locker that no shipment references.
- **Operation**: confirm no shipment uses it as source or target, then delete the locker. Its compartments and route stops are removed with it.
- **SQL**: the foreign keys from `shipments` enforce the check (the delete fails if the locker is referenced); `CASCADE` removes compartments and route stops. **MongoDB**: there are no foreign keys, so the script checks `shipments` explicitly, deletes the locker (compartments are embedded) and runs `$pull` on stops in `routes`. **Neo4j**: check that the locker has no `FROM` / `TO` relationships, then `DETACH DELETE` the locker and its compartments.
- **Indexes**: `shipments (source_locker_id)`, `(target_locker_id)`, `route_stops (locker_id)`. Without them the foreign-key check scans the whole `shipments` table (PostgreSQL only; MariaDB always creates FK indexes).
- **What it shows**: a logically simple delete can carry a hidden cost in referential-integrity checks.

---

## 5. Medium Scenarios

### C2 – Register a shipment with its first tracking event
- **Input**: sender id, recipient contact, source and target locker, size class.
- **Operation** (one transaction): read the tariff valid today for the size class, generate a tracking number, insert the shipment with its price, and insert a `CREATED` event.
- **MongoDB**: find the tariff, then `insertOne` a shipment with embedded `recipient` and `events[0]`. **Neo4j**: match the customer, lockers and tariff, then create the shipment, the event and 5 relationships (`SENT`, `FROM`, `TO`, `PRICED_BY`, `HAS_EVENT`).
- **What it shows**: reading before writing and writing several entities. Compares 2 rows vs 1 document vs 2 nodes + 5 relationships.

### C6 – Add a locker with its compartments
- **Input**: code, depot id, address, location, compartment layout (e.g. 10 × S, 12 × M, 8 × L).
- **Operation** (one transaction): insert the locker and about 30 compartments.
- **SQL**: one insert plus a multi-row insert. **MongoDB**: one `insertOne` with a `compartments` array. **Neo4j**: create the locker, `UNWIND` the compartments into nodes with `HAS_COMPARTMENT`, and add `SERVED_BY` to the depot.
- **What it shows**: writing a parent with its children: 1 document vs about 31 rows or nodes.

### R2 – A customer's shipments in a date range with a status filter
- **Input**: customer id (preferably a business customer with many shipments), date range (e.g. 90 days), set of statuses, page size 50.
- **Operation**: filter by sender, `created_at` range and `status IN (…)`, sort by `created_at DESC`, `LIMIT 50`. Return the source / target locker city with each shipment.
- **SQL**: `shipments` + 2 joins to `lockers`. **MongoDB**: `aggregate` with `$match` / `$sort` / `$limit` + `$lookup` to `lockers`. **Neo4j**: `(c)-[:SENT]->(s)`, then `(s)-[:FROM]->()`, `(s)-[:TO]->()`.
- **Indexes**: `shipments (sender_id, created_at)`. The status filter runs on rows the index has already narrowed down.
- **What it shows**: a composite index with a residual filter, sort + limit, and joins compared with `$lookup`.

### R6 – Depot monthly delivery report
- **Input**: depot id, month.
- **Operation**: for shipments picked up in that month from lockers served by the depot, count them and compute the average delivery time (`PICKED_UP` event time − `DROPPED_OFF` event time), grouped by size class.
- **SQL**: `lockers` (by `depot_id`) → `shipments` → `tracking_events` (conditional aggregation) + `GROUP BY`. **MongoDB**: `aggregate` with `$match` on depot lockers and status, `$filter` over the embedded `events`, then `$group`. **Neo4j**: `(:Depot)<-[:SERVED_BY]-(:Locker)<-[:TO]-(s:Shipment)-[:HAS_EVENT]->(e)` with aggregation.
- **Indexes**: `lockers (depot_id)`, `shipments (status, updated_at)`, `tracking_events (status, event_time)`, MongoDB multikey `events.status / events.eventTime`.
- **What it shows**: aggregation across 4 entity types over a bounded subset. Embedded history (computed inside one document) is compared with joined history.

### U1 – Change the status of a shipment
- **Input**: tracking number, next status allowed by the status flow (e.g. `COLLECTED → IN_HUB`), facility or locker id.
- **Operation** (one transaction): check that the current status allows the transition, update `status` / `updated_at`, and insert a tracking event.
- **MongoDB**: a single atomic `updateOne({trackingNumber, status: <expected>}, {$set, $push})`, with no transaction needed. **Neo4j**: `SET` on the shipment, then create the event with `HAS_EVENT` and `AT`.
- **What it shows**: the core write workload. Compares single-document atomicity with a multi-row transaction, and shows the cost of a growing embedded array.

### U4 – Redirect a shipment to another locker
- **Input**: tracking number of a shipment not yet delivered to the locker (e.g. `IN_HUB`), new target locker id.
- **Operation** (one transaction): check that the new locker is `ACTIVE` and has a `FREE` compartment of the shipment's size, update `target_locker_id`, and insert an event with semi-structured `details`: `{"reason": "RECIPIENT_REQUEST", "previousTargetLockerId": …, "newTargetLockerId": …}`.
- **MongoDB**: `$elemMatch` on the locker's `compartments`, then `$set` + `$push` of an event with an embedded `details` document. **Neo4j**: replace the `TO` relationship; `details` is stored as a JSON string.
- **What it shows**: semi-structured data in each model (`JSONB` / `JSON` / embedded document / string) and the cost of a validation read before the write.

### D4 – Delete a customer with all their shipments
- **Input**: customer id (individual: about 10–50 shipments; a business customer can be a larger variant).
- **Operation**: delete the customer, which removes their shipments, which removes their tracking events (a two-level cascade).
- **SQL**: one `DELETE`; `ON DELETE CASCADE` does the rest. **MongoDB**: transaction with `deleteMany` on shipments by `senderId`, then `deleteOne` on the customer (events are embedded). **Neo4j**: `DETACH DELETE` the customer, their shipments and the shipments' events.
- **Indexes**: `shipments (sender_id, …)`. Without it, the cascade in PostgreSQL scans `shipments`.
- **What it shows**: cascades declared in the schema vs cascades written in the application, within a bounded set.

### D5 – Remove a retired vehicle with its GPS history
- **Input**: id of a vehicle with status `RETIRED`.
- **Operation**: delete the vehicle, which removes its GPS positions (about 10M / number of vehicles), and set `routes.vehicle_id` to `NULL`.
- **All engines**: the GPS positions are deleted in batches of 10,000, each committed (see §3); SQL then deletes the vehicle (`ON DELETE SET NULL` clears `routes.vehicle_id`). **MongoDB**: `deleteMany` per batch, then a transaction with `updateMany` on `routes` (`$unset: vehicleId`, as optional fields are left out) and `deleteOne`. **Neo4j**: `DETACH DELETE` of the `GpsPosition` nodes with `CALL { … } IN TRANSACTIONS`, then of the vehicle.
- **Indexes**: `gps_positions (vehicle_id, recorded_at)`.
- **What it shows**: a medium-sized cascade over the largest table, and the cost of deleting many nodes and relationships in a graph.

---

## 6. Advanced Scenarios

### C3 – Bulk import of GPS positions
- **Input**: a batch of 10,000 positions (e.g. 50 vehicles × 200 points) generated with a fixed seed.
- **Operation**: bulk insert in batches of 1,000. SQL uses multi-row `INSERT`, MongoDB `insertMany`, Neo4j `UNWIND $rows … CREATE`.
- **What it shows**: write throughput (rows / s) and how much it drops when the time and spatial indexes exist. This provides the insert-cost data for the [hypothesis](../analysis/business-analysis.md#6-research-hypothesis).

### C5 – Create a daily courier route
- **Input**: depot id, date.
- **Operation** (one transaction):
  1. choose an `ACTIVE` driver and an `ACTIVE` vehicle of the depot that have no route on that date;
  2. create a route with status `PLANNED`;
  3. pick up to 30 lockers of the depot that have shipments waiting for collection (`DROPPED_OFF`), ordered by distance from the depot;
  4. insert them as stops with `stop_order` and `planned_arrival` (start time + `stop_order` × 10 min).
- **SQL**: `INSERT … SELECT` for the stops; ordering by `ST_Distance` / `ST_Distance_Sphere`. **MongoDB**: several queries + `insertOne` of a route with embedded `stops`. **Neo4j**: one Cypher query: `MATCH` the depot, a free driver and vehicle, and lockers with pending shipments, then `ORDER BY point.distance(…)`, `CREATE` the route and the `STOP` relationships.
- **What it shows**: a write driven by complex reads across 6 entity types. Route optimisation is out of scope; ordering by distance is enough.

### R3 – Nearest lockers with a free compartment
- **Input**: point (lon, lat), size class, N = 5, maximum radius (e.g. 5 km).
- **Operation**: the N nearest `ACTIVE` lockers that have at least one `FREE` compartment of the size class, with the distance and the number of free compartments.
- **PostGIS**: `ST_DWithin` + `ORDER BY location <-> point` (KNN uses the index). **MariaDB**: bounding-box prefilter (`MBRContains`) + `ORDER BY ST_Distance_Sphere`. **MongoDB**: `$geoWithin` `$centerSphere` + `compartments: {$elemMatch}`, then the distance computed in the pipeline (`$geoNear` would fail without the 2dsphere index, in the phase without indexes). **Neo4j**: `point.distance()` with the point index + an `EXISTS { (l)-[:HAS_COMPARTMENT]->(c {…}) }` subquery.
- **Distance**: every engine computes the great-circle distance on the same sphere (the PostGIS mean Earth radius, 6,371,008.8 m), so all engines return the same lockers in the same order. MariaDB passes the radius to `ST_Distance_Sphere`; MongoDB and Neo4j use the haversine formula (Neo4j's `point.distance` uses a different radius, so it is only the prefilter, with a 1% margin). C5 and U6 use the same distance.
- **Indexes**: spatial index on `lockers.location`, `compartments (locker_id, size_class, status)`.
- **What it shows**: geospatial capabilities of each engine. This is the same kind of query as hypothesis query Q3.

### R5 – Shortest path between two lockers
- **Input**: source and target locker id (in different regions).
- **Operation**: route locker → depot → facilities linked by `facility_connections` → depot → locker with the minimum total `distance_m`. Return the facility sequence, the total distance and the total transit time.
- **SQL**: `WITH RECURSIVE` with a path array, a cycle check and a depth limit, then `ORDER BY` total distance `LIMIT 1`. The depth limit is 8 hops: the longest optimal path between two depots has 6 (a unit test checks this). **MongoDB**: `$graphLookup` finds the reachable facilities; the weighted path is chosen in the script (a limitation of the model). **Neo4j**: `apoc.algo.dijkstra` (weighted) or `SHORTEST` (by number of hops).
- **What it shows**: graph traversal, where the graph model is expected to win. The facility network is small and does not grow with the dataset size, so time differences come from the engines, not from data volume.

### U2 – Bulk status update of all shipments on a route
- **Input**: id of an `IN_PROGRESS` route with about 100–300 shipments in status `OUT_FOR_DELIVERY`.
- **Operation** (one transaction): set every shipment on the route to `READY_FOR_PICKUP`, insert one tracking event per shipment (at its target locker), and set the route to `COMPLETED`.
- **SQL**: a set-based `UPDATE … WHERE route_id = ?` + `INSERT INTO tracking_events SELECT …`. **MongoDB**: `updateMany` with an update pipeline (`$set` status, `$concatArrays` the new event using `$targetLockerId`). **Neo4j**: `MATCH (s)-[:ON_ROUTE]->(r)`, `SET`, and `CREATE` an event per row.
- **Indexes**: `shipments (route_id)`.
- **What it shows**: set-based updates and inserts vs per-document changes.

### U6 – Deactivate a locker and redirect its incoming shipments
- **Input**: id of a locker that is the target of pending shipments (status between `CREATED` and `IN_HUB`).
- **Operation** (one transaction):
  1. set the locker to `INACTIVE`;
  2. for each size class among the pending shipments, find the nearest `ACTIVE` locker with a free compartment of that size (as in R3);
  3. update `target_locker_id` of all pending shipments;
  4. insert an event per shipment with `details = {"reason": "LOCKER_INACTIVE", "previousTargetLockerId": …, "newTargetLockerId": …}`.
- **MongoDB**: several operations in a transaction; `updateMany` with an update pipeline per size class (the event takes the shipment's `$status`). **Neo4j**: one query that rewires the `TO` relationships.
- **Indexes**: `shipments (target_locker_id)`, spatial index on `lockers.location`.
- **What it shows**: one business operation that combines a spatial search, a bulk update and semi-structured data.

### D2 – Purge GPS positions older than N days
- **Input**: a cutoff date. GPS positions cover 50 days and each call moves the cutoff one day forward, so it deletes the oldest remaining day: about 2% of `gps_positions`. The same share at every size keeps the sizes comparable, and successive calls never delete the same rows.
- **Operation**: range delete on `recorded_at`, in batches of 10,000 (see [section 3](#3-execution-rules)).
- **SQL**: `DELETE … WHERE recorded_at < ?` in batches. **MongoDB**: `deleteMany` (a TTL index would be the production choice, but it cannot be measured). **Neo4j**: `CALL { … DETACH DELETE … } IN TRANSACTIONS OF 10000 ROWS`.
- **Indexes**: `gps_positions (recorded_at)`. Each other index on the table adds maintenance cost, so this scenario shows the write cost of indexes (hypothesis H1 in the requirements).
- **What it shows**: mass deletion from the largest table.

### D3 – Archive picked-up shipments older than N months
- **Input**: a cutoff for `status = 'PICKED_UP' AND updated_at < cutoff`. Each call moves the cutoff 10 days forward, so it deletes the picked-up shipments of the next 10 days of the 18-month history: about 2% of shipments.
- **Operation**: delete the matching shipments; their tracking events (about 6 per shipment) are removed by the cascade. Exporting to an archive is out of scope; only the delete is measured.
- **SQL**: batched `DELETE` + `CASCADE` to `tracking_events`. **MongoDB**: `deleteMany` (events are embedded, so there is no cascade). **Neo4j**: batched `DETACH DELETE` of each shipment and its event nodes.
- **Indexes**: `shipments (status, updated_at)`, `tracking_events (shipment_id, …)` for the cascade.
- **What it shows**: the largest delete with a cascade. This is where embedding is expected to have its biggest advantage.

---

## 7. Changes to the Business Analysis List

| ID | Before | Now | Reason |
|---|---|---|---|
| C3 | Append a tracking event to a shipment. | Bulk import of GPS positions. | Appending an event is already part of U1 and U4. A bulk insert was missing and provides the insert-cost data for the hypothesis. |
| R6 | Count shipments and average delivery time per depot per month (whole network). | Same metrics for **one** depot and **one** month, grouped by size class. | Gives the second Medium read; the indexes in db-design still apply. A network-wide version can be used in the scalability tests. |
| U6 | Mark a locker as inactive. | Deactivate a locker **and redirect its incoming shipments**. | Setting one status is the same as U3 / U5. The extended version is a realistic Advanced update. |

---

## 8. Seeder Requirements

The scenarios need these data states in every dataset size:

| Needed for | Data |
|---|---|
| D1 | Shipments in status `CREATED` (only the `CREATED` event). |
| D6 | Lockers with no shipments (but with compartments and route stops). |
| D5 | `RETIRED` vehicles with GPS history, referenced by past routes. |
| D4, R2 | Customers with few shipments (individual) and many shipments (business). |
| U2 | `IN_PROGRESS` routes with shipments in `OUT_FOR_DELIVERY`. |
| U3, C5 | `PLANNED` routes; per depot and date, at least one driver and vehicle with no route. |
| U4, U6 | Shipments in `IN_HUB` and earlier; lockers that are the target of several pending shipments; free compartments of every size. |
| C5 | Shipments in `DROPPED_OFF` spread over the lockers of each depot. |
| R6, D3 | Shipments in `PICKED_UP` spread over at least 12 months, with `DROPPED_OFF` and `PICKED_UP` events. |
| D2, R4 | GPS positions spread evenly over time for every vehicle. |
| R5 | A connected facility network (depots ↔ hubs) with paths of several hops. |

---

## 9. Indexes Missing from db-design

These scenarios rely on indexes that [db-design.md](../infra/db/db-design.md) does not list yet:

| DBMS | Index | Scenario |
|---|---|---|
| SQL, MongoDB | `routes (route_date, driver_id)`, `routes (route_date, vehicle_id)` – optional, `routes` grows by about depots × days | C5 |
