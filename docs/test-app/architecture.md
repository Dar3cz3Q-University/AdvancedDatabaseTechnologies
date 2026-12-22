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
| `handle` / `set_call_timeout()` / `call_scope()` / `rollback()` / `is_timeout()` | What the scenario methods get, and the call timeout and failure handling (see 3.4). |
| `telemetry_snapshot()` | Read cumulative server counters; the runner records the difference before vs after each call (see 5.2). |
| `capture_plans(run)` | Run one call through a handle that records the statements it sends, then return the plan of each (`EXPLAIN` / `explain` / `PROFILE`, see 5.4). |
| `storage()` | Size of the data and indexes in bytes (see 5.3). |
| `server_version()` / `server_settings()` | Version and configuration (buffer and cache sizes), stored in the session metadata. |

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
- The hypothesis queries (Q1–Q3, variants A/B/C) use the same base class and measured calls, but are not in the registry and have their own session with an index profile per variant (see 3.6).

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

**Pools.** Each parameter set has an `id` (`R1-0001`, …), used as `params_id` in the results. Values use the SQL column names; times are ISO 8601 UTC. Pools have 100 sets, except the heavy scenarios (C3 16, D2 8, D3 8, D5 8, D6 40, U2 16, U6 40); the runner's warm-up + runs × iterations must fit in the pool, so these scenarios set their own `warmup` / `iterations` (C3 and U2: 1 + 3 × 5, D2, D3 and D5: 2 + 3 × 2, D6 and U6: 4 + 3 × 12). Records that scenarios insert get **fresh ids** from the pool (after the last id of each table), so every engine inserts the same ids. C3 stores only the recipe of its 10,000-row batch; `expand_gps_batch()` rebuilds the rows. D2 and D3 move the cutoff forward with every call, so each call deletes a new slice of about 2%.

### 3.4 Runner (`runner.py`)

For one engine and one dataset size, a **session** is:

```
for phase in [no_indexes, indexes]:
    drop schema → create schema → load data → (phase == indexes: create indexes)
    for scenario in order(reads, creates, updates, deletes):     # bulk deletes last
        warm-up: W calls (not recorded); the last one captures the query plans
        for run in 1..R (R ≥ 3):
            for iteration in 1..scenario.iterations:
                params = next unused parameter set from the pool
                setup → snapshot → ⏱ call engine method ⏱ → snapshot → check
                append measurement to measurements.jsonl
```

After loading (and creating the indexes) the runner records the storage size and the telemetry noise of the phase (see 5.2) in `meta.json`.

**Same starting state without restoring data.** Each iteration and each run uses **disjoint** parameter sets (a different shipment, vehicle, route, or a different time slice for D2 / D3). This means no restore is needed between runs, which would be very slow for 10M records. The dataset is only rebuilt between the two index phases. Bulk deletes run last, so they do not change the data that other scenarios work on.

**Timeout**: a timeout per call (`bench run --timeout`, default 300 s), set only while the scenarios run (not while loading or building indexes): PostgreSQL `statement_timeout`, MariaDB `max_statement_time`, MongoDB `pymongo.timeout()` around each call, Neo4j a transaction timeout on every query. A call that times out is recorded with `status: "timeout"` and the remaining iterations of that run are skipped; their parameter sets are still consumed, so a `params_id` always belongs to the same run and iteration in every engine. This matters for the "without indexes" phase at 10M records.

**Failure**: an exception is recorded with `status: "error"` and the message, the connection is rolled back, and the session continues.

**Commands**: `bench run <engine> <size> [-s C1 -s R1] [--phase indexes] [--runs 3] [--timeout 300]` runs a session and writes `results/<session>/`; `bench verify <size>` compares the latest session of every engine (or `--session` directories).

---

### 3.5 Scalability test (`scale.py`, `bench scale`)

A separate session, `results/<time>_<engine>_<size>_scale/`, on freshly loaded data with the test-phase indexes. For each scenario (default R1, R3, R6: point, geo and aggregate read; C4: insert; U1: row update + event insert) and each number of clients N (default 1, 4, 16):

- N client **processes** (not threads, so the Python GIL does not limit the clients), each with its own connection;
- each runs its warm-up calls (default 2), then all wait at a barrier and run their measured calls (default 25) from the common start;
- every call gets its own parameter set. Reads repeat their CRUD pool; writes take unused sets from the larger pools in `params/scale/` (C4: 1,000 new positions; U1: every shipment whose next status has a facility – DROPPED_OFF → COLLECTED, COLLECTED → IN_HUB, IN_HUB → OUT_FOR_DELIVERY).

`measurements.jsonl` has one line per measured call with `workers`, `worker`, `start_ms` (from the common start) and `wall_ms`. Throughput = successful calls ÷ time from the common start to the end of the last call; the report adds p50 / p95 latency per N. No digests or telemetry: the concurrent calls of one N are not comparable one by one. The clients run on the same host as the database, so at high N they compete with it for CPU; `matrix.sh --stats` shows the container's share.

### 3.6 Hypothesis experiment (`hypothesis.py`, `bench hypothesis`)

A separate session for PostgreSQL and MariaDB, `results/<time>_<engine>_<size>_hypothesis/`, for the variants of [business-analysis.md §6](../analysis/business-analysis.md#6-research-hypothesis). The data is loaded once; before each variant all `ix_*` indexes are dropped and only the variant's own index on `gps_positions` is created: A none, B `ix_gps_positions_lat_lon`, C `ix_gps_positions_location`.

| Query | Parameters |
|---|---|
| Q1S / Q1M / Q1L | radius 500 m / 5 km / 300 km (the large one covers about 40–90% of the table) |
| Q2 | radius 5 km, window of 7 of the 50 days |
| Q3 | 10 nearest GPS positions; B and MariaDB's C search within a 5 km box, A and PostgreSQL's C (KNN) without a limit |

- Every variant and engine gets the same points (around random city centres), computed from the dataset's seed; 2 warm-up calls, then 3 runs × 5 iterations.
- Q1 and Q2 return the number of positions, the sum of their ids and the last `recorded_at` instead of the rows, so the time shows finding the rows, not transferring them. `recorded_at` is in neither index, so no variant is answered from its index alone.
- In Q2 no variant has an index on `recorded_at`: the time window is a filter after the spatial search.
- `phase` in the measurements and plan files is the variant, so `bench verify --session …` checks that all variants return the same rows.

## 4. Timing Rules

| Included in the measured time | Excluded |
|---|---|
| Sending the query, server execution, transferring and **fully reading** the result, commit | Opening the connection, choosing parameters, `setup`, `check`, telemetry snapshots, query plans |

- Clock: `time.perf_counter_ns()`.
- PostgreSQL runs without prepared statements (`prepare_threshold=None` in psycopg): every call is planned for its own parameters, as in the saved `EXPLAIN`. Otherwise the server may switch to a generic plan in the middle of a session.
- **Warm cache**: measurements are taken after the warm-up. Cold-cache measurements would need a container restart between calls; that is out of scope and is stated in the report.
- The client is the same for every engine and runs on the same host, so client overhead is comparable. Each engine uses its official driver (see §7).

---

## 5. Telemetry

### 5.1 Measured for every call (all engines)

`wall_ms` (client time), `rows` (returned or affected), `status`.

### 5.2 Engine-specific, per call: `server`

Before and after each measured call the runner takes `telemetry_snapshot()`, outside the timed block, and stores `server` = after − before − noise (never below 0). **Noise** is what taking the snapshots adds by itself (the snapshot's own statements, background work). It is measured at the start of every phase as the smallest difference between back-to-back snapshots and stored in `meta.json` (`phases.<phase>.telemetry_noise`).

`exec_ms` (server time) is present for every engine; the other metrics are engine-specific.

| Engine | Source | Metrics in `server` |
|---|---|---|
| PostgreSQL | `pg_stat_statements` summed over the database; the snapshot query leaves itself out. Needs `shared_preload_libraries` (compose); the app creates the extension. | `exec_ms`, `statements`, `rows`, `blks_hit`, `blks_read`, `blks_dirtied`, `blks_written`, `temp_blks`, `wal_bytes` |
| MariaDB | `performance_schema` statement summary of this connection (needs `--performance-schema=ON` and `SELECT` on it, both in compose), `information_schema.SESSION_STATUS` | `exec_ms`, `statements`, `rows_examined`, `rows_sent`, `rows_affected`, `handler_read_*`, `handler_write` / `_update` / `_delete`, `select_scan`, `select_full_join`, `sort_merge_passes`, `created_tmp_disk_tables`, `innodb_buffer_pool_read_requests` / `_reads` (server-wide) |
| MongoDB | `serverStatus` (server-wide: MongoDB has no per-connection counters; the runner is the only client) | `exec_ms` (`opLatencies`), `ops`, `keys_examined`, `docs_examined`, `docs_returned` / `_inserted` / `_updated` / `_deleted`, `cache_pages_requested`, `cache_pages_read` |
| Neo4j | Driver result summary of every query run through the session | `exec_ms` (`result_available_after` + `result_consumed_after`, whole milliseconds per query), `queries`, `nodes_created` / `_deleted`, `relationships_created` / `_deleted`, `properties_set` |

The metrics are not equal across engines (e.g. PostgreSQL pages vs WiredTiger cache pages), and `exec_ms` covers slightly different things (PostgreSQL and MariaDB: statement execution; MongoDB: operation latency in the server; Neo4j: time to the first and the last record). The report uses `wall_ms` for cross-engine comparisons and `server` for the per-engine analysis.

### 5.3 Per session (`meta.json`)

- `server_version`, `server_settings` (buffer and cache sizes, e.g. `shared_buffers`, `innodb_buffer_pool_size`, WiredTiger cache, Neo4j heap and page cache).
- Per phase: `load_s` / `load_total_s`, `index_creation_s` (indexes phase), `storage` after load and index creation, `telemetry_noise`.
- `storage`: PostgreSQL `pg_database_size`, `pg_table_size` / `pg_indexes_size` of the tables; MariaDB `information_schema.TABLES` `DATA_LENGTH` / `INDEX_LENGTH` (InnoDB estimates; the primary key is part of the data); MongoDB `dbStats` after `fsync` (`dataSize` uncompressed, `storageSize`, `indexSize`); Neo4j `apoc.monitor.store()` after a checkpoint (store files, without indexes). When an engine cannot report a value, the error is stored in its place and the session goes on.

Container CPU and RAM (`docker stats`) are read on the host: `matrix.sh --stats` (step 9) samples the database container every 5 s into `stats_<engine>_<size>.jsonl` of the matrix run.

### 5.4 Query plans (`plans/`)

The last warm-up call of every scenario runs through a recording handle (PostgreSQL / MariaDB: a connection proxy; MongoDB: a second client with a command listener, so the measured client has no listener; Neo4j: the session records its queries). Every recorded statement is then explained:

| Engine | Reads | Writes |
|---|---|---|
| PostgreSQL | `EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)` | `EXPLAIN (FORMAT JSON)` (not executed) |
| MariaDB | `ANALYZE FORMAT=JSON` | `EXPLAIN FORMAT=JSON` |
| MongoDB | `explain` with `executionStats` (updates and deletes are planned, not applied; `insert` cannot be explained and keeps the error) | |
| Neo4j | `PROFILE` (db hits, rows) | `EXPLAIN` |

A statement counts as a write when it contains `INSERT` / `UPDATE` / `DELETE` / `MERGE` (SQL) or `CREATE` / `MERGE` / `SET` / `DELETE` / `REMOVE` (Cypher). A statement the engine cannot explain keeps the error in place of the plan.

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
  meta.json              # git commit, engine version & settings, dataset size & seed,
                         # per phase: load time, index creation time, storage, telemetry noise
  measurements.jsonl     # one line per measured call
  plans/<scenario>_<phase>.json   # {engine, scenario, phase, params_id,
                                  #  statements: [{statement, params, plan | error}]}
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

`digest` is a hash of the canonical result and check (see 3.2). `bench verify` compares digests for the same `params_id` across engines and both phases; a mismatch means one implementation is wrong. Calls that timed out or failed are counted, not compared. `error` is present only when `status` is not `ok`; `server` (see 5.2) only when it is `ok`.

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
