#!/usr/bin/env bash
# Run the whole test suite against a temporary Postgres in Docker.
set -e
docker start jobscout-pg 2>/dev/null || docker run -d --name jobscout-pg -p 5433:5432 \
    -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=jobscout_test postgres:17
trap 'docker stop jobscout-pg' EXIT
until docker exec jobscout-pg pg_isready -q -h localhost -U postgres; do sleep 0.5; done

# on the same line, so pytest actually receives the variable
JOBSCOUT_TEST_DSN=postgresql://postgres:postgres@localhost:5433/jobscout_test python -m pytest
