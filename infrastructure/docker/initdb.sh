#!/bin/sh
# Runs once on an empty data volume. Creates the RLS-bound app role and the
# separate analytics demo database with its read-only role.
set -e
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" <<SQL
CREATE EXTENSION IF NOT EXISTS vector;
CREATE ROLE eiaop_app LOGIN PASSWORD '${APP_DB_PASSWORD}' NOSUPERUSER NOBYPASSRLS;
GRANT CONNECT ON DATABASE ${POSTGRES_DB} TO eiaop_app;
CREATE ROLE analytics_ro LOGIN PASSWORD '${ANALYTICS_DB_PASSWORD}' NOSUPERUSER;
ALTER ROLE analytics_ro SET default_transaction_read_only = on;
ALTER ROLE analytics_ro SET statement_timeout = '15s';
CREATE DATABASE analytics_demo;
CREATE DATABASE eiaop_test;
REVOKE CONNECT ON DATABASE ${POSTGRES_DB} FROM PUBLIC;
REVOKE CONNECT ON DATABASE analytics_demo FROM PUBLIC;
GRANT CONNECT ON DATABASE analytics_demo TO analytics_ro;
SQL
psql -U "$POSTGRES_USER" -d eiaop_test -c "CREATE EXTENSION IF NOT EXISTS vector"
