# Remaining tasks (M37 audit, 2026-12-24)

Ordered by what blocks real use first. Nothing below is claimed as done.

## Blocking real use

1. **Obtain authorised real datasets**: DEM, rainfall, land use, soil, groundwater,
   cadastral, boundaries, environmental and hazard layers. Load them with provenance and
   re-run the workflow ([docs/DATASETS.md](docs/DATASETS.md)).
2. **Review and approve every provisional rule set** with the responsible officers and
   engineers:
   - permission registry (designations marked "(verify)");
   - structure rules;
   - feasibility rules;
   - MCDA weights;
   - CN table;
   - hazard thresholds;
   - BOQ and execution templates;
   - document-organiser packages;
   - letter templates, **including the Tamil wording**.
3. **Import and verify a current Schedule of Rates** (a second user verifies). Retire
   the demonstration rates from any real project.
4. **Field-test the PWA on real phones**: service-worker offline reload (registration
   failed in the desktop app's embedded browser and is untested), real GPS accuracy,
   camera capture and EXIF, and offline-then-sync with poor connectivity.

## Product gaps

5. **Frontend screens for running analyses**. Terrain, flow, watersheds, drainage,
   runoff, candidate generation, screening runs, MCDA and ranking runs, and ML training
   are API-only today (the demo seed runs them). The frontend displays all their results.
6. **Frontend authoring screens**:
   - design input editing and review;
   - BOQ editing and review;
   - cost estimate creation and review;
   - rate-schedule import and verification;
   - letter editing, review, authorisation and dispatch (drafts can be made through the
     assistant);
   - permission-case assignment and dependency editing;
   - rule-set review;
   - dataset upload.
7. **ML ranking** needs officer-recorded outcomes before a model can be trained and
   evaluated ([docs/MODEL_EVALUATION.md](docs/MODEL_EVALUATION.md)).
8. **Assistant**:
   - collect and label real English and Tamil questions;
   - evaluate an LLM before enabling one;
   - consider a semantic embedder (the current one is lexical).
9. **Village and service-area inputs** for budget optimisation through the UI.
10. **Offline basemap** (local tile server or MBTiles) for demos without internet.

## Engineering and operations

11. **Job queue**. Processing runs on in-process worker threads, so production is one
    backend process. Celery and RQ are not used. Redis is only health-checked; it
    provides no caching or queueing yet. Move jobs to a queue before scaling out.
12. **Browser end-to-end tests** (for example Playwright). Screens were checked by hand
    in this session.
13. **Security**:
    - an independent security review or penetration test;
    - dependency audit (`npm audit` reports advisories in dev dependencies; not
      triaged);
    - Content-Security-Policy header (not set yet).
14. **Operations**:
    - real TLS certificates;
    - a restore drill from backup (scripts written, not run against a real outage);
    - alerting wired to `scripts/healthcheck.sh`.
15. **Load testing** with concurrent users and district-scale rasters.
