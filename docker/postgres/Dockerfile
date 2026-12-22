# PostgreSQL 18 + PostGIS 3.7, built locally because postgis/postgis images are amd64-only.
# Same recipe as the official image (github.com/postgis/docker-postgis, 18-3.7),
# without the extensions the project does not use (topology, tiger geocoder).
FROM postgres:18-trixie

# Exact PGDG package version, as pinned by the official 18-3.7 image.
# If apt reports it as not found, PGDG has released a newer build: take the current
# POSTGIS_VERSION from the official 18-3.7/Dockerfile.
ARG POSTGIS_VERSION=3.7.0+dfsg-1.pgdg13+2

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        postgresql-$PG_MAJOR-postgis-3=$POSTGIS_VERSION \
        postgresql-$PG_MAJOR-postgis-3-scripts \
    && rm -rf /var/lib/apt/lists/*

# Runs once, on first start, in POSTGRES_DB
COPY 10_postgis.sql /docker-entrypoint-initdb.d/
