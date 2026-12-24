# JALNIVA

AI-assisted water conservation structure siting, engineering planning and government
decision support for Kanniyakumari district (Kanniyakumari Hackathon, problem KKH-12).

> Status: **Modules 01–04** (foundation, authentication/RBAC, geospatial database, data
> acquisition) are in place. See [MODULE_STATUS.md](MODULE_STATUS.md) and
> [ARCHITECTURE.md](ARCHITECTURE.md). No siting or hydrological analysis exists yet. Files
> named `synthetic_*` are generated test data, not real observations.

## Principles

- GIS and hydrology calculations are deterministic and explainable.
- Every stored value records its source, units, confidence and timestamp.
- Demonstration data is always labelled as such; ownership, approvals and geography are never invented.
- AI output is advisory. It never certifies engineering safety; a qualified engineer must.

## Repository layout

| Path | Purpose |
|---|---|
| `backend/` | FastAPI service (Python 3.11, SQLAlchemy, Alembic) |
| `frontend/` | React + TypeScript + Vite + Tailwind web app |
| `agents/` | LangGraph agent workflows (later modules) |
| `gis/` | Reusable geospatial processing (GDAL, Rasterio, GeoPandas) |
| `models/` | ML model code and trained artifacts (artifacts git-ignored) |
| `datasets/` | `raw/`, `processed/`, `storage/` (git-ignored) and `demo/` data |
| `reports/` | Report templates and generated outputs |
| `tests/` | Cross-service integration tests (unit tests live beside each service) |
| `infrastructure/` | Database init scripts and deployment configuration |
| `docs/` | Design notes and decisions |
| `scripts/` | Developer scripts |

## Requirements

- Docker with Compose v2
- For running services on the host: [uv](https://docs.astral.sh/uv/) (installs Python 3.11 itself) and Node.js 20.19+

## Getting started

```bash
cp .env.example .env
```

### Option A: everything in Docker

```bash
make up
```

- Frontend: http://localhost:5173
- API docs: http://localhost:8000/api/v1/docs
- Readiness: http://localhost:8000/health/ready

Stop with `make down`. Data stays in the `pgdata` volume.

### Option B: databases in Docker, apps on the host (lighter, faster reload)

```bash
./scripts/dev.sh
```

or step by step:

```bash
make infra
make install
make migrate
make backend
make frontend
```

(`make backend` and `make frontend` each block, so run them in separate terminals.)

### First administrator

Accounts are created by invitation only. Create the first organization and platform
administrator once (password from `JALNIVA_BOOTSTRAP_PASSWORD` in `.env`, or prompted):

```bash
make bootstrap EMAIL=you@example.gov.in NAME="Your Name" ORG="District Water Resources" SLUG=kk-dwr
```

Then sign in at http://localhost:5173 and invite colleagues from **Members & invitations**.
The invitation link is shown once; send it through an official channel.

### Synthetic demo files

```bash
make fixtures
```

writes clearly labelled synthetic GeoTIFF, NetCDF, Shapefile ZIP, GeoJSON, KML and CSV
files to `datasets/demo/synthetic/` for trying the upload API.

### Ports

PostgreSQL and Redis are published on **5433** and **6380** so they don't clash with a
system PostgreSQL/Redis on the default ports. All ports bind to `127.0.0.1` only. If
port 8000 is taken on your machine, set `BACKEND_HOST_PORT` in `.env` (and
`JALNIVA_API_URL` for `make test-integration`).

## Tests

```bash
make test
make test-integration
```

`make test` needs `docker compose up -d db` for the database tests: they create and drop a
throwaway `jalniva_test` database (override with `JALNIVA_TEST_DATABASE_URL`) and skip
themselves if PostgreSQL is unreachable. `make test-integration` needs the full stack.

## Resource budget

Compose memory limits: PostgreSQL 1 GB, Redis 256 MB (128 MB data cap), backend 1 GB,
frontend 512 MB: about 2.8 GB at most. Idle, the stack uses roughly 300 MB.
