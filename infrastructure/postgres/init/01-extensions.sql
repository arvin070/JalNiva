-- Runs once, on first start of an empty data volume.
-- Alembic migration 0001 also enables these (idempotently) for non-Docker databases.
CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS postgis_raster;
