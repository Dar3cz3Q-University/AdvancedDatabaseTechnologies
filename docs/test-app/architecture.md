# Test Application – Architecture

A Python application (managed with **uv**) that loads the same dataset into the four DBMS, runs the [test scenarios](../use-cases/test-scenarios.md), measures execution time plus engine telemetry, and writes the results to files for the report. The databases run from [docker-compose.yml](../../docker-compose.yml), one at a time.

---

## 1. Goals

1. **Adding a scenario = adding one file.** The file holds the scenario's metadata and its implementation for all four engines, side by side.
2. **Every scenario runs on every engine.** The registry refuses to run a scenario that is missing an engine implementation, and `bench list` shows the coverage matrix.
3. **Fair measurement.** Every engine gets the same parameters and data, the same timing boundaries, and the same warm-up.
4. **Results are raw and append-only.** Every measured call is stored. Aggregation happens later, in the reporting step, so it can be changed without re-running the tests.
5. **Correctness is checked.** Results from different engines are compared, not only timed.

---

## 2. Overview

```
            ┌──────────── bench (CLI, typer) ────────────┐
            │  generate │ seed │ indexes │ run │ report   │
            └─────┬─────┴──┬───┴────┬────┴──┬──┴────┬────┘
                  │        │        │       │       │
   ┌──────────────▼─┐  ┌───▼────────▼──┐ ┌──▼──────┐│
   │ Data generator │  │ Engine adapters│ │ Runner  ││
   │ (canonical     │  │ postgres       │ │ warm-up ││
   │  dataset +     │─▶│ mariadb        │◀│ runs ×  ││
   │  param pools)  │  │ mongo          │ │ iter.   ││
   └───────┬────────┘  │ neo4j          │ │ timing  ││
           │           │ schema/indexes │ └──┬──────┘│
       data/<size>/    │ telemetry      │    │       │
       (CSV, params)   │ explain        │ Scenario   │
                       └────────────────┘ registry   │
                                          (1 file /  │
                                           scenario) │
                                             │       ▼
                                     results/<session>/ ──▶ report (CSV + charts)
                                     meta.json, measurements.jsonl, plans/
```

---

## 3. Components

### 3.1 Engine adapters (`engines/`)

One adapter per DBMS with the same interface:

| Method | Purpose |
|---|---|
| `connect()` / `close()` | Open a connection with the same settings in every run (autocommit off, explicit commit). |
| `create_schema()` / `drop_schema()` | Run the DDL from `schema/<engine>/`. |
| `create_indexes()` / `drop_indexes()` | Switch between the "without indexes" and "with indexes" phases. The time taken to create the indexes is also recorded. |
| `load(directory)` | Bulk-load the canonical dataset from `data/<size>/` (see 3.3). Returns the time per table / collection. |
| `counts()` | Rows per SQL table name; embedded arrays (MongoDB) and relationships (Neo4j) count as the table they replace, so the result compares with `manifest.json`. |
| `telemetry_snapshot()` | Read server counters; the runner records the difference before vs after each call (see 5.2). |
| `explain(query)` | Capture the query plan (`EXPLAIN` / `explain()` / `PROFILE`). |
| `server_info()` | Version and configuration (buffer sizes), stored in the session metadata. |

DDL and index definitions are kept as plain files (`schema/postgres/*.sql`, `schema/mariadb/*.sql`, `schema/mongo/*.py`, `schema/neo4j/*.cypher`) so they can be reviewed alongside [db-design.md](../infra/db/db-design.md).

### 3.2 Scenarios (`scenarios/`)

One module per scenario, registered with a decorator (full example: [r1_track_shipment.py](../../src/dbbench/scenarios/r1_track_shipment.py)):

```python
@register
class R1TrackShipment(Scenario):
    id = "R1"
    op = Op.READ
    level = Level.EASY
    title = "Track a shipment"
    # warmup = 10, iterations = 30 (defaults; calls per run, each with its own parameters)

    def postgres(self, db, p: dict) -> Rows:          # db: psycopg connection
        return sql_rows(db, SELECT, p)                # %(name)s parameters, commits

    mariadb = postgres                                # same SQL in both engines → share it

    def mongo(self, db, p: dict) -> Rows:             # db: pymongo Database
        s = db["shipments"].find_one({"trackingNumber": p["tracking_number"]})
        return [{"tracking_number": s["trackingNumber"], ...} for e in s["events"]]

    def neo4j(self, db, p: dict) -> Rows:             # db: Neo4jSession
        return db.run(MATCH, p)                       # RETURN … AS snake_case
```

Rules:

- An engine method contains **only the measured work**. It must fully consume its result (no lazy cursors left open) and commit its own transaction. A read returns rows as dicts with the **same snake_case keys** in every engine; a write returns the number of rows / documents / nodes it changed.
- Optional hooks run **outside** the timer: `setup(p)` turns a parameter set into call arguments (e.g. ISO strings → datetimes), `check(engine, db, p)` reads the database back after a write (C1: the stored customer), `normalize(result)` changes the result before comparison (e.g. sorting). `{"result": normalize(result), "check": check(…)}` is hashed into the `digest`.
- Driver differences are removed by `results.canonical()` before hashing: datetimes in UTC with millisecond precision (naive = UTC), `Decimal` / `Decimal128` / float as a float rounded to 6 places, Neo4j temporal types as Python values, `None` left out of dicts (MongoDB leaves out NULL fields).
- The registry rejects a scenario that is missing an engine method, an id, a level or an operation. `bench list` prints the scenarios in run order: reads, creates, updates, deletes, and within an operation easy → advanced (bulk deletes last).
- The hypothesis queries (Q1–Q3, variants A/B/C) use the same mechanism, but with their own index profiles (see step 11 of the [build plan](build-plan.md)).

### 3.3 Data generator and loaders (`datagen/`)

- **One deterministic generator** (fixed seed) writes a **canonical dataset** per size to `data/<size>/` as CSV files, one file per relational table. Every engine is loaded from these files, so all four hold the same data with the same ids.
- **Loaders** use each engine's bulk path. All of them read the files on the client side, so no file has to be on the database server:
  - PostgreSQL: `COPY … FROM STDIN (FORMAT csv)`, then the identity sequences are moved past the loaded ids and `VACUUM (ANALYZE)` runs;
  - MariaDB: `LOAD DATA LOCAL INFILE` (every field through a user variable: empty → NULL, WKT → point), any warning stops the load, then `ANALYZE TABLE`;
  - MongoDB: `insert_many` in batches of 10,000 documents built from the CSVs with polars (child tables embedded, `id` → `_id`, GeoJSON points, `Decimal128` money, JSON text → embedded documents, NULL fields left out);
  - Neo4j: `UNWIND $rows` batches of 10,000 rows per transaction, nodes matched by `id` through the uniqueness constraints.

  `bench seed <engine> <size>` drops and recreates the schema (without test-phase indexes), loads the data, prints the time per step and checks `counts()` against `manifest.json`.
- **Parameter pools**: the generator also writes `data/<size>/params/<scenario>.json`. Scenarios that change data get their **own dedicated targets** (e.g. D1 gets its own `CREATED` shipments, D5 its own `RETIRED` vehicles), so scenarios never interfere with each other. This implements the seeder requirements listed in [test-scenarios.md §8](../use-cases/test-scenarios.md#8-seeder-requirements).

`bench generate [small|medium|large] [--seed 42] [--out data]` writes, per size:

```
data/<size>/
  <table>.csv            # 13 files, ids 1..n in every table
  params/<scenario>.json # 24 pools, one parameter set per measured call
  manifest.json          # size, seed, END, row counts, pool sizes
```

**Sizes.** The size is the number of GPS positions (the largest table, as in the hypothesis). Shipments are a tenth of it; the other tables follow from the shipments. The facility network (25 depots, 4 hubs) is the same in every size.

| Table | small | medium | large |
|---|---|---|---|
| gps_positions | 500,000 | 1,000,000 | 10,000,000 |
| shipments | 50,000 | 100,000 | 1,000,000 |
| tracking_events (~6.6 per shipment) | ~330,000 | ~660,000 | ~6,900,000 |
| customers (shipments / 20) | 2,500 | 5,000 | 50,000 |
| lockers (shipments / 50), compartments (~30 per locker) | 1,000 / ~30,000 | 2,000 / ~60,000 | 20,000 / ~600,000 |
| vehicles per depot (drivers: one more) | 4 | 4 | 20 |
| GPS positions per vehicle and day | 100 | 200 | 400 |

The large size takes about 25 s and 3 GB of RAM to generate and 1.4 GB on disk.

**Time line.** The dataset's "now" (`END`) is fixed at 2026-12-01 12:00 UTC, so the same seed always gives the same files. Shipments are created during the 540 days before `END` and run through the status flow (2% cancelled, 3% expired and returned); a shipment's status is its last event before `END`. GPS positions cover the 50 full days before `END`; routes exist from 50 days before to 14 days after it (COMPLETED / IN_PROGRESS today / PLANNED). Writes in the pools happen after `END`.

**CSV format** (the loaders rely on it): header row, comma separator, `"` quoting, UTF-8; an empty unquoted field is NULL; timestamps `YYYY-MM-DD HH:MM:SS` in UTC; dates `YYYY-MM-DD`; JSON columns (`details`, `telemetry`) as JSON text. `location` as WKT `POINT(longitude latitude)` (SRID 4326), next to the numeric `latitude` / `longitude`, so the SQL loaders fill the spatial column straight from the file. Column types: `datagen/files.py`.

**Pools.** Each parameter set has an `id` (`R1-0001`, …), used as `params_id` in the results. Values use the SQL column names; times are ISO 8601 UTC. Pools have 100 sets, except the heavy scenarios (C3 16, D2 8, D3 8, D5 8, D6 40, U2 16, U6 40); the runner's warm-up + runs × iterations must fit in the pool. Records that scenarios insert get **fresh ids** from the pool (after the last id of each table), so every engine inserts the same ids. C3 stores only the recipe of its 10,000-row batch; `expand_gps_batch()` rebuilds the rows. D2 and D3 move the cutoff forward with every call, so each call deletes a new slice of about 2%.

### 3.4 Runner (`runner.py`)

For one engine and one dataset size, a **session** is:

```
for phase in [no_indexes, indexes]:
    drop schema → create schema → load data → (phase == indexes: create indexes)
    for scenario in order(reads, creates, updates, deletes):     # bulk deletes last
        warm-up: W calls (not recorded)
        for run in 1..R (R ≥ 3):
            for iteration in 1..scenario.iterations:
                params = next unused parameter set from the pool
                setup → snapshot → ⏱ call engine method ⏱ → snapshot → check
                append measurement to measurements.jsonl
        capture query plan once (separate call, not timed)
```

**Same starting state without restoring data.** Each iteration and each run uses **disjoint** parameter sets (a different shipment, vehicle, route, or a different time slice for D2 / D3). This means no restore is needed between runs, which would be very slow for 10M records. The dataset is only rebuilt between the two index phases. Bulk deletes run last, so they do not change the data that other scenarios work on.

**Timeout**: a timeout per call (`bench run --timeout`, default 300 s), set only while the scenarios run (not while loading or building indexes): PostgreSQL `statement_timeout`, MariaDB `max_statement_time`, MongoDB `pymongo.timeout()` around each call, Neo4j a transaction timeout on every query. A call that times out is recorded with `status: "timeout"` and the remaining iterations of that run are skipped; their parameter sets are still consumed, so a `params_id` always belongs to the same run and iteration in every engine. This matters for the "without indexes" phase at 10M records.

**Failure**: an exception is recorded with `status: "error"` and the message, the connection is rolled back, and the session continues.

**Commands**: `bench run <engine> <size> [-s C1 -s R1] [--phase indexes] [--runs 3] [--timeout 300]` runs a session and writes `results/<session>/`; `bench verify <size>` compares the latest session of every engine (or `--session` directories).

---

## 4. Timing Rules

| Included in the measured time | Excluded |
|---|---|
| Sending the query, server execution, transferring and **fully reading** the result, commit | Opening the connection, choosing parameters, `setup`, `check`, telemetry snapshots, query plans |

- Clock: `time.perf_counter_ns()`.
- **Warm cache**: measurements are taken after the warm-up. Cold-cache measurements would need a container restart between calls; that is out of scope and is stated in the report.
- The client is the same for every engine and runs on the same host, so client overhead is comparable. Each engine uses its official driver (see §7).

---

## 5. Telemetry

### 5.1 Measured for every call (all engines)

`wall_ms` (client time), `rows` (returned or affected), `status`.

### 5.2 Engine-specific, read as the difference before vs after each call or from the driver

| Engine | Source | Metrics |
|---|---|---|
| PostgreSQL | `pg_stat_database`, `pg_stat_statements` (requires `shared_preload_libraries`; a compose change in the telemetry step) | server execution time, `blks_hit` / `blks_read`, tuples read / returned / inserted / updated / deleted |
| MariaDB | `SHOW SESSION STATUS`, `performance_schema` | `Handler_read_*`, `Innodb_rows_*`, `Innodb_buffer_pool_read_requests` / `_reads`, server execution time |
| MongoDB | `explain("executionStats")` (plan step), `serverStatus` | `totalKeysExamined`, `totalDocsExamined`, `executionTimeMillis`, opcounters |
| Neo4j | driver result summary, `PROFILE` (plan step) | `result_available_after`, `result_consumed_after` (server time), db hits, counters (nodes / relationships created and deleted) |

Telemetry is stored as a free-form `server` object per measurement, because each engine reports different metrics. The report uses the common metrics for cross-engine comparisons and the engine-specific ones for the per-engine analysis.

### 5.3 Per session

Load time, index creation time, database size on disk (`pg_database_size`, `information_schema` sizes, `dbStats`, Neo4j store size).

Container CPU and RAM (`docker stats`) can only be read on the host, because the devcontainer has no access to Docker. It is an optional host-side script (step 9).

---

## 6. Results Format

**JSON Lines** (`.jsonl`) for raw measurements, one line per call:

- appended line by line, so a crashed session loses at most one line and can be resumed;
- telemetry differs per engine, and JSON stores nested, engine-specific objects without empty columns;
- readable by `polars.read_ndjson` / `pandas.read_json(lines=True)` with no extra tooling;
- plain text, easy to diff and inspect.

CSV was rejected because engine-specific telemetry would need dozens of mostly-empty columns. Parquet was rejected because it cannot be appended to line by line. Aggregated results for the report (averages of runs, before vs after indexes) are generated from the JSONL as **CSV** plus charts in the reporting step.

```
results/<YYYYMMDD-HHMMSS>_<engine>_<size>/
  meta.json              # git commit, engine version & config, image tag, CPU/RAM limits,
                         # dataset size & seed, load time, index creation time, DB size
  measurements.jsonl     # one line per measured call
  plans/<scenario>_<phase>.json   # EXPLAIN / explain() / PROFILE output
```

Example line:

```json
{"session": "20261203-101500_postgres_medium", "engine": "postgres", "size": "medium",
 "phase": "indexes", "scenario": "R1", "op": "read", "level": "easy",
 "run": 2, "iteration": 17, "params_id": "R1-0217", "status": "ok",
 "wall_ms": 0.842, "rows": 7, "digest": "9f1c…",
 "server": {"exec_ms": 0.31, "blks_hit": 14, "blks_read": 0},
 "ts": "2026-12-03T10:16:02.114Z"}
```

`digest` is a hash of the canonical result and check (see 3.2). `bench verify` compares digests for the same `params_id` across engines and both phases; a mismatch means one implementation is wrong. Calls that timed out or failed are counted, not compared. `error` is present only when `status` is not `ok`; `server` is added in the telemetry step.

---

## 7. Technology

| Area | Choice | Note |
|---|---|---|
| Python / project | Python 3.13, uv, `src/` layout, `uv.lock` committed | |
| PostgreSQL driver | `psycopg[binary]` 3 | C implementation |
| MariaDB driver | `mariadb` (official Connector/Python, C) | needs `libmariadb-dev` in the devcontainer. Alternative: `PyMySQL` (pure Python, no system dependency, but noticeably more client overhead). |
| MongoDB driver | `pymongo` | |
| Neo4j driver | `neo4j` + `neo4j-rust-ext` | the Rust extension speeds up result decoding |
| CLI / config | `typer`, `pydantic-settings` (configured from env / `.env`, shared with docker compose; database hosts default to `127.0.0.1`) | |
| Data generation | `faker` (`pl_PL`) for small pools of names and addresses, `numpy` for the volumes, `polars` for writing CSV | |
| Reporting | `polars`, `matplotlib` | |
| Quality | `pytest`, `ruff` | |

---

## 8. Repository Layout

```
pyproject.toml, uv.lock, .python-version
src/dbbench/
  main.py           # bench … (CLI)
  config.py
  model.py          # Engine, Op, Level, Measurement
  engines/          # base.py, postgres.py, mariadb.py, mongo.py (+ mongo_docs.py), neo4j.py (+ neo4j_load.py)
  scenarios/        # base.py, registry.py, c1_register_customer.py, …, d6_remove_locker.py
  datagen/          # spec.py (sizes, time line), world.py (cities, facility network), tables.py,
                    # params.py (pools), generator.py, files.py (CSV column types, readers)
  runner.py
  results.py        # JSONL writer, meta, verify
  report/
schema/             # postgres/, mariadb/, mongo/, neo4j/
tests/
data/               # generated datasets – gitignored
results/            # measurements – gitignored (or committed final runs only)
```
