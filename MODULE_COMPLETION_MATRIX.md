# Module completion matrix (M37 audit, 2026-12-24)

Percentages measure **verified functionality**, not file existence. Each row adds up:

- **A, Backend (50)**: implemented, and its automated tests pass (final run: 320 passed, 0 failed, 1 skipped).
- **B, Workflow (15)**: exercised in the end-to-end workflow test (`tests/test_system_integration.py`, through the demo seed); 8 = partly exercised.
- **C, UI (15)**: 15 = results and actions in the frontend; 8 = results visible only; 4 = marginal; 0 = API only.
- **D, Validation (20)**: validated on real data, or reviewed by the responsible authority. For infrastructure modules: verified in the production stack. A negative value means a core claim is unverified.

No domain module scores D: **no real dataset and no reviewed rule set exists yet.**

| # | Module | A | B | C | D | Completion | Evidence / gap |
|---|---|---|---|---|---|---|---|
| 01 | Project foundation | 50 | 15 | 15 | 20 | **100%** | stack, config, health, logging; prod stack verified |
| 02 | Authentication and RBAC | 50 | 15 | 15 | 10 | **90%** | login/refresh verified over HTTPS in prod stack; no independent security review |
| 03 | Geospatial database | 50 | 15 | 8 | 20 | **93%** | PostGIS constraints; geometry/CRS validated in system test; layer editing API-only |
| 04 | Data acquisition | 50 | 15 | 0 | 0 | **65%** | uploads exercised; external provider downloads only tested with mocked HTTP; no upload UI |
| 05 | Preprocessing pipeline | 50 | 0 | 0 | 0 | **50%** | unit/API tests only; not part of the demo workflow; no UI |
| 06 | Terrain analysis | 50 | 15 | 4 | 0 | **69%** | runs in workflow; results only as layer footprints in UI |
| 07 | Watershed delineation | 50 | 15 | 8 | 0 | **73%** | explorer UI read-only; synthetic DEM only |
| 08 | Drainage network | 50 | 15 | 8 | 0 | **73%** | map layer; synthetic DEM only |
| 09 | Rainfall and runoff | 50 | 15 | 8 | 0 | **73%** | runoff ≤ rainfall checked; not calibrated |
| 10 | Soil and groundwater | 50 | 15 | 0 | 0 | **65%** | runs in workflow; no dedicated UI |
| 11 | Candidate site generation | 50 | 15 | 8 | 0 | **73%** | heatmap/map UI; run is API-only |
| 12 | Structure recommendation | 50 | 15 | 8 | 0 | **73%** | re-runs after field acceptance; rules unreviewed |
| 13 | MCDA (AHP + TOPSIS) | 50 | 15 | 8 | 0 | **73%** | provisional weights; ranking consistency checked |
| 14 | ML site ranking + agent | 50 | 8 | 8 | 0 | **66%** | no real outcome labels: only the MCDA-baseline path runs in the workflow |
| 15 | Hazard screening | 50 | 15 | 8 | 0 | **73%** | thresholds provisional; no hazard layers in demo |
| 16 | Environmental screening + agent | 50 | 15 | 8 | 0 | **73%** | no environmental layers in demo |
| 17 | Land and cadastral analysis | 50 | 15 | 8 | 0 | **73%** | no cadastral data in demo (all 'unknown') |
| 18 | Permission and compliance engine + agent | 50 | 15 | 8 | 0 | **73%** | registry unverified ('(verify)' designations) |
| 19 | Feasibility decision | 50 | 15 | 8 | 0 | **73%** | re-runs after field acceptance; rules unreviewed |
| 20 | Engineering design workspace + agent | 50 | 15 | 8 | 0 | **73%** | view-only UI; templates unreviewed; conceptual |
| 21 | Water storage and recharge | 50 | 15 | 8 | 0 | **73%** | mass balance closes; DEM synthetic |
| 22 | Hydrological scenarios | 50 | 15 | 0 | 0 | **65%** | runs in workflow; no UI |
| 23 | Parametric 3D visualisation | 50 | 15 | 15 | 0 | **80%** | GLB validated (trimesh); viewer UI |
| 24 | Digital model and physical export | 50 | 15 | 15 | 0 | **80%** | miniature parts watertight; preview in UI |
| 25 | Bill of Quantities | 50 | 15 | 8 | 0 | **73%** | every formula re-derived in system test; editing API-only |
| 26 | Cost estimation | 50 | 15 | 8 | 0 | **73%** | demonstration rates only; no verified SoR |
| 27 | Budget optimisation + agent | 50 | 15 | 15 | 0 | **80%** | budget constraints verified; run form in UI |
| 28 | Execution planning + agent | 50 | 15 | 8 | 0 | **73%** | Gantt in UI; approvals/progress API-only |
| 29 | Document organizer | 50 | 15 | 15 | 0 | **80%** | OCR verified in container, skipped on host |
| 30 | Official letters (EN/TA) + agent | 50 | 15 | 4 | 0 | **69%** | no letter screen (assistant drafts only); Tamil unreviewed |
| 31 | Permission and approval management | 50 | 15 | 15 | 0 | **80%** | hash-chained history; actions in UI |
| 32 | Preliminary DPR | 50 | 15 | 15 | 0 | **80%** | DOCX/PDF verified; cached export |
| 33 | Frontend dashboard | 50 | 15 | 8 | 0 | **73%** | 15 screens on live data, checked by hand; analysis-run and authoring screens missing; no browser test suite |
| 34 | Multi-agent assistant (12 agents) | 50 | 15 | 15 | 0 | **80%** | deterministic mode verified; no LLM evaluated; tiny routing set |
| 35 | Offline field PWA | 50 | 15 | 15 | -10 | **70%** | service-worker offline shell unverified; no real device GPS/camera |
| 36 | Integration and deployment | 50 | 15 | 15 | 5 | **85%** | prod stack verified (TLS, headers, auth, backup); restore drill and real TLS not done |

**Mean completion: 75%.** 36 of 36 modules are functional (implemented and passing their automated tests). 3 are at 90 % or more; none is validated on real Kanniyakumari data.

**Production-ready**: M01–M03 and the M36 deployment tooling are verified in a production-style stack. **No analysis module is production-ready**: each needs real data and reviewed rules first (see [REMAINING_TASKS](REMAINING_TASKS.md)).
