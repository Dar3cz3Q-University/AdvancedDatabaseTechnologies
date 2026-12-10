#!/bin/bash
# Runs once, on first start (empty data volume), after the database and user exist.
# The test app reads its own statement statistics from performance_schema.
mariadb -uroot -p"${MARIADB_ROOT_PASSWORD}" \
    -e "GRANT SELECT ON performance_schema.* TO '${MARIADB_USER}'@'%';"
