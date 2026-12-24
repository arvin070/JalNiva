# tests

Cross-service tests. Unit tests live beside each service (`backend/tests`, `frontend/src/**/*.test.ts`).

- `integration/`: runs against a live stack: `make up`, then `make test-integration`.
