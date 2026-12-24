# JALNIVA system audit (M37, 2026-12-24)

**Correction to the M37 brief.** It said all 36 modules had already been executed. They
had not: M32–M36 did not exist when M37 was requested. They were implemented and
verified in this session first, so that this audit covers real code.

## Headline numbers (each with its evidence)

| Measure | Value | Evidence |
|---|---|---|
| Functional modules | **36 / 36** implemented, with passing automated tests | [MODULE_COMPLETION_MATRIX](MODULE_COMPLETION_MATRIX.md) |
| Mean verified completion | **75 %**: 3 modules ≥ 90 %; none validated on real data | same |
| Functional AI agents | **12 / 12** (deterministic tool agents plus a LangGraph orchestrator); **0 LLM runs** | [AI_AGENT_STATUS](AI_AGENT_STATUS.md) |
| API operations | **313** (273 paths) | `docs/openapi.json` |
| Operations exercised by automated tests | **281** (238 returned a success response; 43 only through refusal or validation paths); **32 never called by a test** | route log of the final test run (list in the appendix) |
| Backend tests | **320 passed, 0 failed, 1 skipped** (OCR: no English/Tamil Tesseract data on the host; verified in the container) | final `pytest` run, 167 s |
| Frontend | typecheck clean; **15 Vitest tests pass**; production build succeeds | `tsc -b`, `vitest run`, `vite build` |
| Stack integration tests | **2 passed** against the running dev stack | `tests/integration` |
| End-to-end workflow | **32 / 32 steps succeed** (demo seed), then validated | `tests/test_system_integration.py` |
| Real datasets | **0** | [DATASET_STATUS](DATASET_STATUS.md) |
| Synthetic datasets | 5 (DEM, land use, rainfall, soil, wells), plus demonstration rates and documents | same |
| Lint and migrations | ruff clean; migrations 0001–0025 apply; `alembic check` shows no drift | |

## 1. Module audit

- **Imports**: all 212 backend modules import without error.
- **Placeholders**: no TODO, FIXME, `NotImplementedError` or pass-only functions in
  `app/`. No mock data, `Math.random` or hardcoded statistics in the frontend. Every
  dashboard figure comes from the API.
- **Mocks**: external data-provider HTTP is mocked in the M04 tests only; real provider
  downloads are untested. The demonstration rate schedule is explicit and labelled.
- **Disconnected code**:
  - Redis is only health-checked; it provides no caching or queueing.
  - Celery is not used: jobs run on in-process worker threads. Earlier docstrings
    mention it as a future option.
  - Many analysis runs have no frontend screen. These are reported as gaps, not hidden.

## 2. Backend integration

- FastAPI routes: 313 operations, coverage as above. PostgreSQL 16 / PostGIS 3.4.3 /
  pgvector 0.8.0: healthy. The DB image was rebuilt to add pgvector, and the data was
  kept.
- **Integration defects found and fixed**:
  1. **M09 → M21/M22/M32 contract**. Seasonal runoff was stored as `runoff_season`,
     but readers required `runoff_seasonal`. M21's tests inserted a hand-made row, so
     they hid it. Producer fixed, readers accept both, regression test added.
  2. **Projects with a study area returned 500** on list, detail and update. The
     serialiser validated the raw DB geometry. Once any project had a study area, the
     project list broke for its whole organisation. Fixed, regression test added.
  3. **`migrate` and `backend` built two separate images**. A stale migrate image
     lacked new dependencies, so migrations failed. They now share one image.
  4. **The assistant planner** referenced a non-existent `DesignRecord.updated_at`.
     Fixed.
  5. **Test brittleness**: LangGraph pulls in `httpx2`, which Starlette's TestClient
     prefers, and whose cookie jar merges differently. The refresh-reuse test now sends
     cookies explicitly. The server behaviour was correct throughout.

## 3. GIS and hydrology

The system test checks the following:

- every candidate, watershed, drainage and survey geometry is valid in EPSG:4326;
- candidates lie inside the selected study area and the delineated basin;
- coordinates are in lon/lat order, at Kanniyakumari;
- runoff ≤ rainfall in every year, and dependable ≤ median ≤ heavy;
- the storage water balance closes within 0.5 m³ in every scenario;
- captured volume ≤ inflow.

Metric work uses EPSG:32643. All data is synthetic (see DATASET_STATUS). Hazard "high"
results come from the synthetic rainfall record crossing a provisional threshold; this
is correct behaviour, not a bug.

## 4. AI agents

All 12 are genuine and run deterministically (see AI_AGENT_STATUS). Fabricated output
is prevented by the verification agent, the fixed plans, and the rule that write tools
need an explicit request plus the permission. Every permission-gated tool refuses a field
surveyor (system test).

## 5. Frontend

- 19 screens (including the administration screens) plus the field app read live API data. They were checked by hand in a
  browser against KK-DEMO.
- Defects found and fixed:
  - MapLibre stalled after React's development double-mount;
  - wrong design-completeness display;
  - negated statuses ("not_verified") shown with a good tone;
  - the field app lost rapid edits (stale state).
- Every screen has loading, error and empty states, and a responsive layout.
- Gaps: there are no screens for running analyses or authoring designs, BOQs, costs and
  letters (see REMAINING_TASKS). There is no automated browser test suite.

## 6. End-to-end workflow

| Requested step | Verified by |
|---|---|
| Create project | seed `create project`; Projects screen |
| Select geographical area | seed `select geographical area` (DEM extent, EPSG:32643); system test checks candidates inside it |
| Load datasets | seed (5 synthetic datasets, flagged demo) |
| Analyse terrain | seed `terrain analysis` |
| Delineate watershed | seed; Watershed explorer |
| Calculate runoff | seed (event and seasonal); mass and bounds checks |
| Generate candidate sites | seed (164 sites); heatmap and map |
| Recommend structures | seed; re-run after field acceptance (check dam becomes suitable once field data closes the gaps) |
| Evaluate environmental risks | seed (environment and hazards); Risk & land |
| Check land feasibility | seed; Risk & land |
| Identify permissions | seed checklist and permit cases; Permission tracker |
| Rank suitable locations | seed (MCDA and ranking); ranking consistency checked |
| Record field verification | seed via the M35 sync, with officer acceptance; field app browser test |
| Generate conceptual design | seed (reviewed by a second engineer); Engineering workspace |
| Generate 3D model | GLB validated; parts watertight; 3D viewer |
| Estimate construction cost | seed (demonstration rates, labelled) |
| Optimize budget | seed with scenario run; budget constraints checked |
| Organize documents | seed uploads; ZIP export validated |
| Draft permission letters | seed; PDF export validated; assistant drafts with permission |
| Generate preliminary DPR | seed; PDF says PRELIMINARY DRAFT |
| Export reports | DPR PDF and DOCX, letter PDF, document ZIP, BOQ exports |

## 7. Performance (12 GB RAM, RTX 3050)

See [reports/performance.md](reports/performance.md).

- Reads take 6–65 ms (p50); the GLB model 36 ms; the assistant 40–75 ms.
- DPR PDF export took about 0.7–1 s; it is now cached (repeats take about 8 ms).
- The full synthetic workflow takes about 7 s.
- The backend uses 425 MiB.
- No GPU use, and no model loading at start-up.
- Memory limits fit within 12 GB.
- Not profiled: district-scale rasters and concurrent users.

## 8. Validation run

Backend, frontend, stack integration, end-to-end workflow and export checks are listed
in the table at the top. The production stack was brought up on test ports and checked:

- HTTPS, with an HTTP → HTTPS redirect;
- 5 security headers on every response type (a header-inheritance defect was found and
  fixed);
- login and refresh with secure, path-scoped cookies;
- 401 without a token;
- database and Redis not published;
- first backup written and verified.

The stack and its volumes were then removed.

## 9. Startup commands

```bash
sudo systemctl start docker                      # the daemon is disabled at boot on this laptop
cd ~/Downloads/JalNiva && docker compose up -d   # db (PostGIS+pgvector), redis, migrate, backend, frontend
docker compose exec -e JALNIVA_DEMO_PASSWORD="$(grep ^JALNIVA_DEMO_PASSWORD= .env | cut -d= -f2-)" \
  backend python -m app.demo.seed --reset        # 32/32 steps
# Frontend http://localhost:5173 · API http://localhost:8001/api/v1/docs (ports from .env)
cd backend && uv run pytest -q -p no:warnings    # 320 passed, 1 skipped (~3 min)
cd ../frontend && npx tsc -b && npx vitest run && npm run build
```

Production: [docs/INSTALLATION.md](docs/INSTALLATION.md) and
[docs/OPERATIONS.md](docs/OPERATIONS.md).

## 10. Remaining limitations

See [REMAINING_TASKS](REMAINING_TASKS.md) and
[docs/KNOWN_LIMITATIONS](docs/KNOWN_LIMITATIONS.md). The most important: no real data;
provisional rules and Tamil wording; no analysis-run or authoring screens; PWA offline
shell and devices untested; no LLM evaluated; single-process backend.

## Appendix: API operations never called by an automated test (32)

```
DELETE /auth/sessions/{session_id} · DELETE /organizations/{id}/invitations/{invitation_id}
DELETE /projects/{id}/boq/{boq_id}/items/{code} · DELETE /projects/{id}/members/{user_id}
GET /auth/sessions · GET /boundaries · GET /boundaries/{boundary_id}
GET /datasets/{dataset_id}/versions/{version_id} · GET /design-templates · GET /health (stack test only)
GET /ingest/jobs · GET /ingest/sources/copernicus_dataspace/search · GET /organizations/{id}
GET /organizations/{id}/invitations · GET /organizations/{id}/rate-adjustments
GET /organizations/{id}/rate-schedules · GET /organizations/{id}/rate-schedules/{schedule_id}
GET /permissions/registry · GET /rule-sets/{kind}/{version} · POST /auth/logout-all · POST /mcda/ahp
POST /projects/{id}/assistant/index · POST /projects/{id}/boq/{boq_id}/items
POST /projects/{id}/boq/{boq_id}/recalculate · POST /projects/{id}/cost-estimates/{estimate_id}/recalculate
POST /projects/{id}/jobs/{job_id}/cancel · POST /projects/{id}/letters/{letter_id}/refresh
POST /projects/{id}/permit-cases/{case_id}/evidence/check · POST /rule-sets/{rule_set_id}/retire
PUT /projects/{id}/dpr/{report_id}/inputs · PUT /projects/{id}/execution-plans/{plan_id} · PUT /rule-sets/{rule_set_id}
```

"Not called by a test" means unverified by automation. It does not mean broken, and it
does not mean the endpoint was verified some other way.
