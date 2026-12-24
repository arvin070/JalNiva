# JALNIVA development commands. Run `make help` for the list.
.DEFAULT_GOAL := help
COMPOSE := docker compose

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  %-16s %s\n", $$1, $$2}'

env: ## Create .env from .env.example if missing
	@test -f .env || cp .env.example .env

up: env ## Start the full stack in Docker (db, redis, migrate, backend, frontend)
	$(COMPOSE) up -d --build

infra: env ## Start only PostgreSQL/PostGIS and Redis (for running backend/frontend locally)
	$(COMPOSE) up -d db redis

down: ## Stop the stack (data volume kept)
	$(COMPOSE) down

logs: ## Follow logs of all services
	$(COMPOSE) logs -f --tail=100

ps: ## Show service status
	$(COMPOSE) ps

install: ## Install backend (uv, Python 3.11) and frontend (npm) dependencies locally
	cd backend && uv sync --python 3.11
	cd frontend && npm ci

migrate: ## Apply database migrations from the host
	cd backend && uv run alembic upgrade head

bootstrap: ## Create the first organization + platform admin (EMAIL=... NAME=... ORG=... SLUG=...)
	cd backend && uv run python -m app.cli bootstrap --email "$(EMAIL)" --name "$(NAME)" \
		--org-name "$(ORG)" --org-slug "$(SLUG)"

fixtures: ## Write SYNTHETIC demo files to datasets/demo/synthetic
	cd backend && uv run python -c "from pathlib import Path; from app.ingest.synthetic import write_all; write_all(Path('../datasets/demo/synthetic'))"

backend: ## Run the API locally with reload (needs `make infra`)
	cd backend && uv run uvicorn app.main:app --reload --port 8000

frontend: ## Run the Vite dev server locally
	cd frontend && npm run dev

test: ## Run backend and frontend unit tests
	cd backend && uv run pytest
	cd frontend && npm test

test-integration: ## Run stack tests against a running API (make up first)
	cd backend && uv run pytest ../tests/integration -m integration

lint: ## Lint backend and typecheck frontend
	cd backend && uv run ruff check .
	cd frontend && npm run typecheck

.PHONY: help env up infra down logs ps install migrate bootstrap fixtures backend frontend test \
	test-integration lint
