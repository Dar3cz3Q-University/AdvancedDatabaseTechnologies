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
time: up → `bench run` → down, then `bench verify`), in its own `results/matrix-<time>/`:

```bash
./matrix.sh small                              # or: ./matrix.sh small medium large
./matrix.sh --resume results/matrix-<time>     # after an interruption: skips finished sessions
./matrix.sh --stats small                      # also samples `docker stats` every 5 s
```

Inside the devcontainer, set `POSTGRES_HOST=postgres` (and the same for the other engines) in `.env`.
