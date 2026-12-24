# Installation guide

JALNIVA runs as Docker Compose services: PostgreSQL 16 with PostGIS 3.4 and pgvector,
Redis, the FastAPI backend, and the React frontend. Everything runs locally; no paid
service is required.

## Requirements

- Docker Engine 24+ with the Compose plugin.
- 12 GB RAM is enough. The development stack is capped at about 3 GB in total; the
  production stack at about 4 GB.
- About 10 GB of disk for images, plus your datasets.
- For development outside Docker: Python 3.11 with [uv](https://docs.astral.sh/uv/),
  and Node 20.
- A GPU is **not** needed. No component uses CUDA. An optional local language model
  (Ollama) can use one if you install it yourself.

## Development stack

```bash
cp .env.example .env          # then edit passwords and ports
make up                       # builds images, runs migrations, starts everything
```

- Frontend: <http://localhost:5173>. API: `http://localhost:${BACKEND_HOST_PORT}`
  (8000 by default). Interactive API docs: `/api/v1/docs`.
- The first `make up` builds the database image with pgvector from source, which takes a
  few minutes.
- `migrate` runs `alembic upgrade head` before the backend starts.

### Create the first administrator

```bash
JALNIVA_BOOTSTRAP_PASSWORD='<12+ chars>' make bootstrap EMAIL=you@dept.gov.in \
  NAME="Your Name" ORG="District Water Resources" SLUG=dwr-kk
```

Everyone else joins by invitation (Members & invitations screen).

### Load the demonstration project (synthetic fixtures)

```bash
docker compose exec -e JALNIVA_DEMO_PASSWORD='<12+ chars>' backend \
  python -m app.demo.seed --reset --report /tmp/seed.json
```

This creates the organisation "JALNIVA Demonstration (synthetic fixtures)", six demo
accounts (`demo.admin`, `demo.officer`, `demo.engineer`, `demo.reviewer`, `demo.gis`,
`demo.surveyor` at `jalniva-demo.example.com`, all with the password you gave), and
project **KK-DEMO**. It then runs the complete workflow through the API (31 steps) and
prints each step's result. All of its data is synthetic and labelled as demonstration
data. See [DEMO_GUIDE](../DEMO_GUIDE.md).

### Running parts locally

```bash
make infra                    # only db + redis in Docker
make install                  # uv sync + npm ci
make migrate && make backend  # API on :8000 with reload
make frontend                 # Vite on :5173
```

## Production stack

1. `cp .env.production.example .env.production` and fill in every value: a strong
   `POSTGRES_PASSWORD`, a random `JWT_SECRET` of 48+ characters, and `CORS_ORIGINS` set
   to your HTTPS origin. Keep the file out of version control (it is already in
   `.gitignore`).
2. Put the TLS certificate and key at `infrastructure/nginx/certs/fullchain.pem` and
   `privkey.pem`. For a local trial only, `scripts/make_dev_cert.sh` makes a
   self-signed pair.
3. Start the stack:

   ```bash
   docker compose -f docker-compose.prod.yml --env-file .env.production up -d --build
   ```

4. Create the first administrator:

   ```bash
   docker compose -f docker-compose.prod.yml --env-file .env.production exec backend \
     python -m app.cli bootstrap --email … --name … --org-name … --org-slug …
   ```

What the production stack does differently:

- Only Nginx publishes ports (80 redirects to 443).
- PostgreSQL and Redis are not exposed.
- No source code is mounted.
- The backend runs without reload, behind Nginx.
- Logs rotate (5 × 20 MB per service).
- The `backup` service writes a checked `pg_dump` daily.

Running, monitoring, backups and recovery are covered in
[OPERATIONS](OPERATIONS.md).

## Optional: local language model for the assistant

The assistant works without a model and gives deterministic answers. To let it rephrase
answers and route unclear questions:

```bash
ollama pull qwen2.5:3b        # a small multilingual model; check it fits your GPU/RAM
```

Then set `LLM_PROVIDER=ollama` and `LLM_BASE_URL` (from Docker:
`http://host.docker.internal:11434`). Any answer the model writes is checked against tool
outputs and discarded if it adds facts. **The model's English and Tamil quality has not
been evaluated.**

## Verifying an installation

```bash
make test                     # backend (pytest) and frontend (vitest) unit tests
cd backend && uv run pytest tests/test_system_integration.py   # full workflow + validation
JALNIVA_DEMO_PASSWORD=… uv run python ../scripts/profile_api.py --api http://localhost:8000
```
