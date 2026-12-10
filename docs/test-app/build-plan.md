# Test Application – Build Plan

The application is built in steps, with a review after each step. The architecture is in [architecture.md](architecture.md).

Each step ends with a **Verify** check that shows the step works.

| # | Step | Result | Verify |
|---|---|---|---|
| 0 | **Architecture & plan** | this file + `architecture.md` | review |
| 1 | **Devcontainer prerequisites** | install uv, Python 3.13 (via uv, at build time) and `libmariadb-dev` in the Dockerfile; allow `pypi.org`, `files.pythonhosted.org` in `init-firewall.sh` | after rebuild: `uv --version`, `uv python find 3.13`, `curl -sI https://pypi.org/simple/` returns 200 |
| 2 | **Project skeleton** | `pyproject.toml` (uv, src layout), dependencies, ruff, pytest, `config.py`, `bench` CLI with `ping`, `.gitignore` entries for `.venv/`, `data/`, `results/` | `uv run bench ping --engine <db>` succeeds for each of the 4 databases started with `db.sh` |
| 3 | **Schemas & indexes** | `schema/<engine>/` per [db-design.md](../infra/db/db-design.md); adapter `create/drop_schema`, `create/drop_indexes`; `bench schema` and `bench indexes` commands | integration test: tables, collections, constraints and indexes exist / are gone in each engine |
| 4 | **Data generator** | deterministic canonical dataset in CSV for 3 sizes + parameter pools from [test-scenarios.md §8](../use-cases/test-scenarios.md#8-seeder-requirements); `bench generate` | unit tests: row counts, foreign-key consistency, same seed gives the same files, pools are disjoint |
| 5 | **Loaders** | bulk load per engine; `bench seed` (schema + load); load time recorded | counts per table/collection/label are equal in all 4 engines; load times for the large size noted |
| 6 | **Benchmark core + 2 pilot scenarios** | `Scenario` base, registry, `bench list`, runner (warm-up, runs, iterations, timeout, phases), JSONL writer + `meta.json`, `digest` + `bench verify`; pilots **C1** and **R1** on all 4 engines | `bench run` creates the results directory; `bench verify` reports equal digests across engines |
| 7 | **Telemetry & query plans** | engine `telemetry_snapshot()`, `explain()`; `pg_stat_statements` in compose; per-session sizes and times | pilot results contain `server` metrics and `plans/` files for all engines |
| 8a | **Easy scenarios** | C4, R4, U3, U5, D1, D6 | each: implemented for 4 engines, `bench verify` passes |
| 8b | **Medium scenarios** | C2, C6, R2, R6, U1, U4, D4, D5 | as above |
| 8c | **Advanced scenarios** | C3, C5, R3, R5, U2, U6, D2, D3 | as above |
| 9 | **Full-matrix automation** | host script: for each engine × size → `db.sh up` → `bench seed` → `bench run` (both phases) → `db.sh down`; resumable; optional `docker stats` sampler | one complete run of the small size on all engines without manual steps |
| 10 | **Reporting** | `bench report`: aggregate JSONL → CSV (mean / min / max of runs, p50 / p95), before-vs-after-index comparison, charts per operation / level / size | charts and CSV generated from the step 9 results |
| 11 | **Hypothesis experiment** | queries Q1–Q3 with variants A/B/C (PostgreSQL, MariaDB) as scenarios with their own index profiles | results for 3 sizes; acceptance criteria from the business analysis evaluated |
| 12 | **Scalability tests** (advanced element) | `bench scale` (N concurrent client processes per scenario, its own session), throughput and latency per N | results for e.g. N = 1, 4, 16 on selected scenarios |

Steps 11 and 12 can be swapped or reduced; requirement 16 needs at least two advanced elements. Test automation (step 9) and semi-structured data (scenarios C4, U4, U6) already cover two.
