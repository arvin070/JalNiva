#!/usr/bin/env bash
# Hybrid development: databases in Docker, backend and frontend on the host
# (fastest reload, lowest memory). Ctrl+C stops both app processes.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

[[ -f .env ]] || cp .env.example .env

docker compose up -d db redis
echo "Waiting for PostgreSQL..."
until docker compose exec -T db pg_isready -q; do sleep 1; done

(cd backend && uv sync --python 3.11 -q && uv run alembic upgrade head)
[[ -d frontend/node_modules ]] || (cd frontend && npm ci)

trap 'kill 0' EXIT INT TERM
(cd backend && LOG_FORMAT=console uv run uvicorn app.main:app --reload --port 8000) &
(cd frontend && npm run dev) &

echo "API:      http://localhost:8000/api/v1/docs"
echo "Frontend: http://localhost:5173"
wait
