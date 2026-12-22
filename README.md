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

## Full matrix

`matrix.sh` runs every engine on the given sizes without manual steps (one database at a
time: up → `bench run` → down, then `bench verify`; at the end `bench report`), in its own
`results/matrix-<time>/`:

```bash
./matrix.sh small                              # or: ./matrix.sh small medium large
./matrix.sh --resume results/matrix-<time>     # after an interruption: skips finished sessions
./matrix.sh --stats small                      # also samples `docker stats` every 5 s
./matrix.sh --scale small                      # also bench scale (1, 4, 16 concurrent clients)
```

`bench report` (also on its own: `uv run bench report results/matrix-<time>`) aggregates the newest session per engine and size
into `results/matrix-<time>/report/`:

- `summary.csv` – per size, engine, phase and scenario: mean of the run means, fastest and
  slowest run mean, p50 / p95 of all calls, failed calls;
- `indexes.csv` – mean time without and with the test-phase indexes, `speedup` (> 1: faster
  with indexes);
- `scale.csv` – with `bench scale` sessions: throughput and p50 / p95 per scenario and number
  of clients;
- `charts/` – per operation (`op_<op>_<size>.png`), per level (`level_<size>.png`), index
  effect (`indexes_<size>.png`), scalability (`scale_<size>.png`) and, with more than one size, per size (`size_<op>.png`).

Sizes run as separate matrix runs can be reported together:
`uv run bench report results/matrix-A results/matrix-B results/matrix-C --out results/report-all`.

Inside the devcontainer, set `POSTGRES_HOST=postgres` (and the same for the other engines) in `.env`.
