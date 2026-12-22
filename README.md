# AdvancedDatabaseTechnologies

Comparison of CRUD performance in PostgreSQL + PostGIS, MariaDB, MongoDB and Neo4j.
Documentation: [docs/](docs/) – test application: [docs/test-app/](docs/test-app/).

## Prerequisites

- Docker with Compose
- [uv](https://docs.astral.sh/uv/)
- MariaDB Connector/C (needed to build the `mariadb` driver; already installed in the devcontainer):
  - Linux: `apt install libmariadb-dev`
  - macOS: `brew install mariadb-connector-c` (and `MARIADB_CONFIG`, see Quick start)

`.venv/` in the project directory belongs to the host. The devcontainer keeps its own
environment in `/home/node/.venvs/dbbench` (`UV_PROJECT_ENVIRONMENT`), because both share
the project directory and a Linux venv does not work on macOS (and vice versa).

## Quick start

```bash
cp .env.example .env          # optional – defaults match docker-compose.yml
# macOS only – lets the mariadb driver find Connector/C when it is built:
export MARIADB_CONFIG="$(brew --prefix mariadb-connector-c)/bin/mariadb_config"
uv sync
uv run bench generate small   # dataset + parameter pools in data/small/ (small | medium | large)
./db.sh up postgres           # one database at a time: postgres | mariadb | mongo | neo4j
uv run bench ping postgres
uv run bench seed postgres small   # schema + bulk load, prints the load time
uv run bench run postgres small    # both phases, all scenarios → results/<session>/
./db.sh down postgres         # stops it and deletes its data
```

After running the same size on every engine, `uv run bench verify small` checks that all
engines returned the same results.

## Hypothesis experiment

Proximity queries Q1–Q3 with no index (A), a B-tree on latitude / longitude (B) and a spatial
index (C), in PostgreSQL and MariaDB ([business analysis §6](docs/analysis/business-analysis.md)):

```bash
./db.sh up postgres
uv run bench hypothesis postgres small   # → results/<time>_postgres_small_hypothesis/
./db.sh down postgres
# after both engines: all variants and engines must return the same rows
uv run bench verify small --session results/<postgres session> --session results/<mariadb session>
```

## Full matrix

`matrix.sh` runs every engine on the given sizes without manual steps (one database at a
time: up → `bench run` → down, then `bench verify`; at the end `bench report`), in its own
`results/matrix-<time>/`:

```bash
./matrix.sh small                              # or: ./matrix.sh small medium large
./matrix.sh --resume results/matrix-<time>     # after an interruption: skips finished sessions
./matrix.sh --stats small                      # also samples `docker stats` every 5 s
./matrix.sh --scale small                      # also bench scale (1, 4, 16 concurrent clients)
./matrix.sh --hypothesis small                 # also bench hypothesis (postgres, mariadb)
```

`bench report` (also on its own: `uv run bench report results/matrix-<time>`) aggregates the newest session per engine and size
into `results/matrix-<time>/report/`:

- `summary.csv` – per size, engine, phase and scenario: mean of the run means, fastest and
  slowest run mean, p50 / p95 of all calls, failed calls;
- `indexes.csv` – mean time without and with the test-phase indexes, `speedup` (> 1: faster
  with indexes);
- `scale.csv` – with `bench scale` sessions: throughput and p50 / p95 per scenario and number
  of clients;
- `hypothesis.csv` – with `bench hypothesis` sessions: mean time of variants A, B and C and the
  ratios A/C and B/C (> 1: the spatial index is faster); `hypothesis_verdict.csv`: the acceptance
  criteria per engine and query (empty until all three sizes are measured);
- `charts/` – per operation (`op_<op>_<size>.png`), per level (`level_<size>.png`), index
  effect (`indexes_<size>.png`), scalability (`scale_<size>.png`), the hypothesis (`hypothesis.png`) and, with more than one size, per size (`size_<op>.png`).

Sizes run as separate matrix runs can be reported together:
`uv run bench report results/matrix-A results/matrix-B results/matrix-C --out results/report-all`.

Inside the devcontainer, set `POSTGRES_HOST=postgres` (and the same for the other engines) in `.env`.
