# JALNIVA API reference

Generated from the OpenAPI schema (273 paths, 313 operations, version 0.1.0). Interactive documentation: `/api/v1/docs` on a running server; machine-readable schema: [openapi.json](openapi.json).

All `/api/v1/projects/{project_id}/…` operations need a bearer token and a project role; each operation checks a specific permission (see `app/core/permissions.py`). Errors use the envelope `{"error": {"code", "message", "details", "request_id"}}`.

## 3D visualisation

| Method | Path | Summary |
|---|---|---|
| GET | `/api/v1/projects/{project_id}/viz/candidates/{candidate_id}/cross-section` | Cross Section |
| GET | `/api/v1/projects/{project_id}/viz/candidates/{candidate_id}/manifest` | Manifest |
| GET | `/api/v1/projects/{project_id}/viz/candidates/{candidate_id}/model.glb` | Glb |
| GET | `/api/v1/projects/{project_id}/viz/candidates/{candidate_id}/model.gltf` | Gltf |
| GET | `/api/v1/projects/{project_id}/viz/candidates/{candidate_id}/render.png` | Render — Optional still image via Blender (only when Blender is installed on the server). |

## AI-assisted ranking

| Method | Path | Summary |
|---|---|---|
| GET | `/api/v1/projects/{project_id}/agents/site-selection` | Describe Agent |
| POST | `/api/v1/projects/{project_id}/agents/site-selection` | Call Agent |
| GET | `/api/v1/projects/{project_id}/models` | List Models |
| POST | `/api/v1/projects/{project_id}/models/train` | Train Model |
| GET | `/api/v1/projects/{project_id}/outcomes` | List Outcomes |
| POST | `/api/v1/projects/{project_id}/outcomes` | Record Outcome — Record a verified real-world outcome. Labels from rules, scores or models are |
| POST | `/api/v1/projects/{project_id}/ranking` | Rank Sites |

## analysis results

| Method | Path | Summary |
|---|---|---|
| GET | `/api/v1/projects/{project_id}/analysis-results` | List Results |
| GET | `/api/v1/projects/{project_id}/analysis-results/kinds` | Kinds |
| GET | `/api/v1/projects/{project_id}/analysis-results/latest` | Latest |
| GET | `/api/v1/projects/{project_id}/analysis-results/{result_id}` | Get Result |

## assistant (multi-agent)

| Method | Path | Summary |
|---|---|---|
| GET | `/api/v1/assistant/agents` | Agents — The Orchestrator plus the eleven specialist agents, their tools and permissions. |
| POST | `/api/v1/projects/{project_id}/assistant/ask` | Ask |
| GET | `/api/v1/projects/{project_id}/assistant/conversations` | Conversations |
| GET | `/api/v1/projects/{project_id}/assistant/conversations/{conversation_id}` | Conversation |
| POST | `/api/v1/projects/{project_id}/assistant/index` | Reindex |
| GET | `/api/v1/projects/{project_id}/assistant/search` | Search |

## audit

| Method | Path | Summary |
|---|---|---|
| GET | `/api/v1/audit-logs` | List Audit Logs — Newest first. Scope by organization or project; page with `before`. |

## auth

| Method | Path | Summary |
|---|---|---|
| POST | `/api/v1/auth/invitations/accept` | Accept Invitation |
| GET | `/api/v1/auth/invitations/{token}` | Preview Invitation |
| POST | `/api/v1/auth/login` | Login |
| POST | `/api/v1/auth/logout` | Logout — Ends the session named by the refresh cookie. Works even if the access token expired. |
| POST | `/api/v1/auth/logout-all` | Logout All |
| POST | `/api/v1/auth/refresh` | Refresh |
| POST | `/api/v1/auth/register` | Register |
| GET | `/api/v1/auth/sessions` | List Sessions |
| DELETE | `/api/v1/auth/sessions/{session_id}` | Revoke Session |

## bill of quantities

| Method | Path | Summary |
|---|---|---|
| GET | `/api/v1/projects/{project_id}/boq` | List Boqs |
| POST | `/api/v1/projects/{project_id}/boq` | Create |
| GET | `/api/v1/projects/{project_id}/boq/{boq_id}` | Get Boq |
| GET | `/api/v1/projects/{project_id}/boq/{boq_id}/export.{fmt}` | Export |
| POST | `/api/v1/projects/{project_id}/boq/{boq_id}/items` | Add Item |
| DELETE | `/api/v1/projects/{project_id}/boq/{boq_id}/items/{code}` | Delete Item |
| PUT | `/api/v1/projects/{project_id}/boq/{boq_id}/items/{code}` | Edit Item |
| PUT | `/api/v1/projects/{project_id}/boq/{boq_id}/parameters` | Set Parameters |
| POST | `/api/v1/projects/{project_id}/boq/{boq_id}/recalculate` | Recalculate — Rebuild quantities from the design's current reviewed revision. |
| POST | `/api/v1/projects/{project_id}/boq/{boq_id}/review` | Review |
| POST | `/api/v1/projects/{project_id}/boq/{boq_id}/submit` | Submit |

## candidate sites

| Method | Path | Summary |
|---|---|---|
| GET | `/api/v1/projects/{project_id}/candidates` | Layer — Interactive candidate layer: filterable GeoJSON, highest indicator first. |
| GET | `/api/v1/projects/{project_id}/candidates/clusters` | Clusters |
| GET | `/api/v1/projects/{project_id}/candidates/defaults` | Defaults |
| POST | `/api/v1/projects/{project_id}/candidates/generate` | Generate |
| GET | `/api/v1/projects/{project_id}/candidates/summary` | Summary |
| GET | `/api/v1/projects/{project_id}/candidates/{candidate_id}` | Detail |

## cost estimates

| Method | Path | Summary |
|---|---|---|
| GET | `/api/v1/projects/{project_id}/cost-estimates` | List Estimates |
| POST | `/api/v1/projects/{project_id}/cost-estimates` | Create Estimate |
| GET | `/api/v1/projects/{project_id}/cost-estimates/{estimate_id}` | Get Estimate |
| PUT | `/api/v1/projects/{project_id}/cost-estimates/{estimate_id}` | Edit Estimate |
| GET | `/api/v1/projects/{project_id}/cost-estimates/{estimate_id}/calculations` | Calculations |
| GET | `/api/v1/projects/{project_id}/cost-estimates/{estimate_id}/calculations/{run}` | Calculation |
| GET | `/api/v1/projects/{project_id}/cost-estimates/{estimate_id}/charts/{chart}.svg` | Chart |
| POST | `/api/v1/projects/{project_id}/cost-estimates/{estimate_id}/recalculate` | Recalculate — Re-price with the current BOQ, rates and adjustments; the run is stored. |
| POST | `/api/v1/projects/{project_id}/cost-estimates/{estimate_id}/review` | Review |
| POST | `/api/v1/projects/{project_id}/cost-estimates/{estimate_id}/submit` | Submit |

## data acquisition

| Method | Path | Summary |
|---|---|---|
| POST | `/api/v1/datasets` | Create Dataset |
| POST | `/api/v1/datasets/{dataset_id}/upload` | Upload |
| GET | `/api/v1/datasets/{dataset_id}/versions/{version_id}/file` | Download File |
| POST | `/api/v1/datasets/{dataset_id}/versions/{version_id}/load` | Load Features |
| GET | `/api/v1/ingest/formats` | Formats |
| GET | `/api/v1/ingest/jobs` | List Jobs |
| POST | `/api/v1/ingest/jobs` | Start Download |
| GET | `/api/v1/ingest/jobs/{job_id}` | Get Job |
| GET | `/api/v1/ingest/sources` | Sources |
| GET | `/api/v1/ingest/sources/copernicus_dataspace/search` | Search Sentinel2 |
| GET | `/api/v1/ingest/study-areas` | Study Areas |

## detailed project reports

| Method | Path | Summary |
|---|---|---|
| GET | `/api/v1/projects/{project_id}/dpr` | List Reports |
| POST | `/api/v1/projects/{project_id}/dpr` | Create |
| GET | `/api/v1/projects/{project_id}/dpr/{report_id}` | Get Report |
| POST | `/api/v1/projects/{project_id}/dpr/{report_id}/compile` | Recompile — New version from the current records. Earlier unapproved versions are superseded; |
| GET | `/api/v1/projects/{project_id}/dpr/{report_id}/export.{fmt}` | Export |
| PUT | `/api/v1/projects/{project_id}/dpr/{report_id}/inputs` | Set Inputs |
| POST | `/api/v1/projects/{project_id}/dpr/{report_id}/versions/{version}/review` | Review |
| POST | `/api/v1/projects/{project_id}/dpr/{report_id}/versions/{version}/submit` | Submit |

## digital project model

| Method | Path | Summary |
|---|---|---|
| GET | `/api/v1/projects/{project_id}/digital-model` | Digital Model |
| POST | `/api/v1/projects/{project_id}/digital-model/measure` | Measure — Geodesic lengths (WGS84), enclosed area, and DEM elevations/profile if a DEM is given. |

## documents

| Method | Path | Summary |
|---|---|---|
| GET | `/api/v1/projects/{project_id}/documents` | List Documents |
| POST | `/api/v1/projects/{project_id}/documents` | Upload — Upload a file. Text is extracted (OCR when needed and available) and the document |
| GET | `/api/v1/projects/{project_id}/documents/export.zip` | Export Zip |
| GET | `/api/v1/projects/{project_id}/documents/folders` | Folders — The 12 standard folders (created for the project on first use) with counts. |
| GET | `/api/v1/projects/{project_id}/documents/index` | Index — Searchable index of every document you can read (current versions). |
| GET | `/api/v1/projects/{project_id}/documents/index.csv` | Index Csv |
| GET | `/api/v1/projects/{project_id}/documents/missing-attachments` | Missing Attachments |
| GET | `/api/v1/projects/{project_id}/documents/packages` | Packages |
| GET | `/api/v1/projects/{project_id}/documents/packages/{package_id}` | Package |
| GET | `/api/v1/projects/{project_id}/documents/packages/{package_id}/download.zip` | Package Zip |
| GET | `/api/v1/projects/{project_id}/documents/search` | Search |
| DELETE | `/api/v1/projects/{project_id}/documents/{document_id}` | Archive — Archive (not delete): files and versions are kept. |
| GET | `/api/v1/projects/{project_id}/documents/{document_id}` | Get Document |
| PUT | `/api/v1/projects/{project_id}/documents/{document_id}` | Edit |
| GET | `/api/v1/projects/{project_id}/documents/{document_id}/text` | Document Text |
| POST | `/api/v1/projects/{project_id}/documents/{document_id}/verify` | Verify Checksums — Recompute SHA-256 of every stored version and compare with the recorded value. |
| POST | `/api/v1/projects/{project_id}/documents/{document_id}/versions` | New Version |
| GET | `/api/v1/projects/{project_id}/documents/{document_id}/versions/{version}/download` | Download |

## drainage

| Method | Path | Summary |
|---|---|---|
| POST | `/api/v1/projects/{project_id}/drainage` | Run |
| GET | `/api/v1/projects/{project_id}/drainage/layers/{name}` | Layer |
| GET | `/api/v1/projects/{project_id}/drainage/network` | Network |
| GET | `/api/v1/projects/{project_id}/drainage/nodes` | Nodes |
| GET | `/api/v1/projects/{project_id}/drainage/segments/{segment_id}/{direction}` | Trace |
| GET | `/api/v1/projects/{project_id}/drainage/summary` | Summary |

## engineering design

| Method | Path | Summary |
|---|---|---|
| GET | `/api/v1/design-templates` | Templates |
| GET | `/api/v1/projects/{project_id}/agents/engineering-design` | Describe Agent |
| POST | `/api/v1/projects/{project_id}/agents/engineering-design` | Call Agent |
| GET | `/api/v1/projects/{project_id}/designs` | List Designs |
| POST | `/api/v1/projects/{project_id}/designs` | Create |
| GET | `/api/v1/projects/{project_id}/designs/{design_id}` | Get Design |
| GET | `/api/v1/projects/{project_id}/designs/{design_id}/alternatives` | Alternatives |
| GET | `/api/v1/projects/{project_id}/designs/{design_id}/drawing.svg` | Drawing |
| PUT | `/api/v1/projects/{project_id}/designs/{design_id}/inputs` | Update Inputs |
| POST | `/api/v1/projects/{project_id}/designs/{design_id}/review` | Review |
| GET | `/api/v1/projects/{project_id}/designs/{design_id}/revisions` | Revisions |
| POST | `/api/v1/projects/{project_id}/designs/{design_id}/submit` | Submit |

## environmental screening

| Method | Path | Summary |
|---|---|---|
| GET | `/api/v1/projects/{project_id}/agents/environmental-risk` | Describe Agent |
| POST | `/api/v1/projects/{project_id}/agents/environmental-risk` | Call Agent |
| POST | `/api/v1/projects/{project_id}/environment/screen` | Screen |
| GET | `/api/v1/projects/{project_id}/environment/{result_id}` | Get Screening |

## execution planning

| Method | Path | Summary |
|---|---|---|
| GET | `/api/v1/projects/{project_id}/agents/execution-planning` | Describe Agent |
| POST | `/api/v1/projects/{project_id}/agents/execution-planning` | Call Agent |
| GET | `/api/v1/projects/{project_id}/execution-plans` | List Plans |
| POST | `/api/v1/projects/{project_id}/execution-plans` | Create Plan |
| GET | `/api/v1/projects/{project_id}/execution-plans/{plan_id}` | Get Plan |
| PUT | `/api/v1/projects/{project_id}/execution-plans/{plan_id}` | Edit Plan |
| POST | `/api/v1/projects/{project_id}/execution-plans/{plan_id}/approvals` | Add Officer Record — Technical sanction, administrative approval, budget release, work order or |
| GET | `/api/v1/projects/{project_id}/execution-plans/{plan_id}/gantt.svg` | Gantt |
| GET | `/api/v1/projects/{project_id}/execution-plans/{plan_id}/maintenance` | Maintenance |
| GET | `/api/v1/projects/{project_id}/execution-plans/{plan_id}/maintenance.ics` | Maintenance Ics |
| POST | `/api/v1/projects/{project_id}/execution-plans/{plan_id}/progress` | Add Progress — Mark a task started (only when ready) or completed. |
| GET | `/api/v1/projects/{project_id}/execution-plans/{plan_id}/records` | List Records |
| POST | `/api/v1/projects/{project_id}/execution-plans/{plan_id}/records/{record_id}/revoke` | Revoke |
| POST | `/api/v1/projects/{project_id}/execution-plans/{plan_id}/regenerate` | Regenerate — Rebuild from the current BOQ (e.g. after a design change). |

## feasibility decision

| Method | Path | Summary |
|---|---|---|
| POST | `/api/v1/projects/{project_id}/feasibility/compare` | Compare — Side-by-side comparison from a stored evaluation (default: the latest). |
| POST | `/api/v1/projects/{project_id}/feasibility/evaluate` | Evaluate |
| GET | `/api/v1/projects/{project_id}/feasibility/{result_id}` | Get Result |

## field verification

| Method | Path | Summary |
|---|---|---|
| GET | `/api/v1/projects/{project_id}/field/assignments` | Assignments — For offline caching: visits with site coordinates. |
| POST | `/api/v1/projects/{project_id}/field/assignments` | Assign |
| GET | `/api/v1/projects/{project_id}/field/photos/{photo_id}` | Get Photo |
| GET | `/api/v1/projects/{project_id}/field/sites/{candidate_id}` | Site |
| POST | `/api/v1/projects/{project_id}/field/sites/{candidate_id}/decision` | Decision — Accept, reject or request reassessment of a site after field verification. |
| GET | `/api/v1/projects/{project_id}/field/submissions` | Submissions |
| POST | `/api/v1/projects/{project_id}/field/submissions/{submission_id}/photos` | Upload Photo |
| POST | `/api/v1/projects/{project_id}/field/sync` | Sync — Apply queued device operations in order. Each returns created / updated / merged / |

## geodata

| Method | Path | Summary |
|---|---|---|
| GET | `/api/v1/projects/{project_id}/candidate-sites/{site_id}/context` | Site Context — Spatial context of a candidate site, all computed in PostGIS: |
| GET | `/api/v1/projects/{project_id}/layers` | List Layers |
| POST | `/api/v1/projects/{project_id}/layers/surveys/{feature_id}/verify` | Verify Survey |
| GET | `/api/v1/projects/{project_id}/layers/{layer}` | Get Features |
| POST | `/api/v1/projects/{project_id}/layers/{layer}` | Create Features |
| DELETE | `/api/v1/projects/{project_id}/layers/{layer}/{feature_id}` | Delete Feature |
| GET | `/api/v1/projects/{project_id}/layers/{layer}/{feature_id}` | Get Feature |
| PATCH | `/api/v1/projects/{project_id}/layers/{layer}/{feature_id}` | Update Feature |
| POST | `/api/v1/projects/{project_id}/spatial/intersects` | Intersects — Features of each requested layer that intersect a GeoJSON geometry. |
| GET | `/api/v1/projects/{project_id}/spatial/nearby` | Nearby — Features within radius_m of a point, nearest first. Distances are geodesic metres. |

## hazard screening

| Method | Path | Summary |
|---|---|---|
| GET | `/api/v1/projects/{project_id}/hazards/config` | Config |
| POST | `/api/v1/projects/{project_id}/hazards/screen` | Screen |
| GET | `/api/v1/projects/{project_id}/hazards/{result_id}` | Get Screening |

## health

| Method | Path | Summary |
|---|---|---|
| GET | `/api/v1/health` | Health |
| GET | `/health/live` | Live |
| GET | `/health/ready` | Ready |

## hydrological scenarios

| Method | Path | Summary |
|---|---|---|
| GET | `/api/v1/projects/{project_id}/hydraulic-imports` | List Imports |
| POST | `/api/v1/projects/{project_id}/hydraulic-imports` | Import Result |
| POST | `/api/v1/projects/{project_id}/hydraulic-imports/{import_id}/review` | Review Import |
| POST | `/api/v1/projects/{project_id}/scenarios/run` | Run |
| GET | `/api/v1/projects/{project_id}/scenarios/{run_id}` | Get Run |
| GET | `/api/v1/projects/{project_id}/scenarios/{run_id}/charts/availability.svg` | Availability Chart |
| GET | `/api/v1/projects/{project_id}/scenarios/{run_id}/charts/storage.svg` | Storage Chart |
| GET | `/api/v1/projects/{project_id}/scenarios/{run_id}/compare` | Compare — Scenario × structure table, before vs after downstream availability. |
| GET | `/api/v1/projects/{project_id}/scenarios/{run_id}/map.geojson` | Run Map |

## hydrology

| Method | Path | Summary |
|---|---|---|
| POST | `/api/v1/projects/{project_id}/hydrology/flow` | Run Flow |
| POST | `/api/v1/projects/{project_id}/hydrology/watersheds` | Delineate |
| GET | `/api/v1/projects/{project_id}/watersheds` | List Watersheds |
| GET | `/api/v1/projects/{project_id}/watersheds/at` | Watershed At — The sub-watershed (incremental unit) containing a point, and its downstream chain. |
| GET | `/api/v1/projects/{project_id}/watersheds/{watershed_id}` | Get Watershed |
| GET | `/api/v1/projects/{project_id}/watersheds/{watershed_id}/downstream` | Downstream |
| GET | `/api/v1/projects/{project_id}/watersheds/{watershed_id}/upstream` | Upstream |

## land and cadastre

| Method | Path | Summary |
|---|---|---|
| POST | `/api/v1/projects/{project_id}/land/analyse` | Analyse |
| GET | `/api/v1/projects/{project_id}/land/analyses/{result_id}` | Get Analysis |
| GET | `/api/v1/projects/{project_id}/land/parcels` | Parcels — Cadastral parcels. Owner details are shown only to roles with land:pii_read, and |
| POST | `/api/v1/projects/{project_id}/land/parcels/{parcel_id}/verify` | Verify — Mark ownership verified against a named record (the category itself is unchanged). |

## letters

| Method | Path | Summary |
|---|---|---|
| GET | `/api/v1/projects/{project_id}/agents/documentation` | Describe Agent |
| POST | `/api/v1/projects/{project_id}/agents/documentation` | Call Agent |
| GET | `/api/v1/projects/{project_id}/letters` | List Letters |
| POST | `/api/v1/projects/{project_id}/letters` | Create Letter |
| GET | `/api/v1/projects/{project_id}/letters/templates` | List Templates |
| GET | `/api/v1/projects/{project_id}/letters/{letter_id}` | Get Letter |
| PUT | `/api/v1/projects/{project_id}/letters/{letter_id}` | Edit Letter |
| POST | `/api/v1/projects/{project_id}/letters/{letter_id}/authorize` | Authorize — Records that an authorised officer approved this reviewed text for dispatch. The |
| POST | `/api/v1/projects/{project_id}/letters/{letter_id}/dispatch` | Dispatch — Record that the signed letter was sent by the office. The authorised (unsigned) |
| GET | `/api/v1/projects/{project_id}/letters/{letter_id}/export.{fmt}` | Export |
| POST | `/api/v1/projects/{project_id}/letters/{letter_id}/refresh` | Refresh — Re-read the project records (e.g. after a sanction was recorded). |
| POST | `/api/v1/projects/{project_id}/letters/{letter_id}/review` | Review |
| POST | `/api/v1/projects/{project_id}/letters/{letter_id}/submit` | Submit |

## meta

| Method | Path | Summary |
|---|---|---|
| GET | `/api/v1/version` | Version |

## multi-criteria analysis

| Method | Path | Summary |
|---|---|---|
| POST | `/api/v1/mcda/ahp` | Ahp |
| GET | `/api/v1/mcda/defaults` | Defaults |
| POST | `/api/v1/projects/{project_id}/mcda/run` | Run Mcda |
| GET | `/api/v1/projects/{project_id}/mcda/{result_id}` | Get Mcda |
| POST | `/api/v1/projects/{project_id}/mcda/{result_id}/recalculate` | Recalculate — Same candidates, values and options as a stored run, with new weights. |

## organizations

| Method | Path | Summary |
|---|---|---|
| GET | `/api/v1/organizations` | List Organizations |
| POST | `/api/v1/organizations` | Create Organization |
| GET | `/api/v1/organizations/{organization_id}` | Get Organization |
| GET | `/api/v1/organizations/{organization_id}/invitations` | List Invitations |
| POST | `/api/v1/organizations/{organization_id}/invitations` | Invite |
| DELETE | `/api/v1/organizations/{organization_id}/invitations/{invitation_id}` | Revoke Invitation |
| GET | `/api/v1/organizations/{organization_id}/members` | List Members |
| PATCH | `/api/v1/organizations/{organization_id}/members/{user_id}` | Update Member |

## permission and approval workflow

| Method | Path | Summary |
|---|---|---|
| GET | `/api/v1/permits/workflow` | Workflow |
| GET | `/api/v1/projects/{project_id}/permit-cases` | List Cases |
| POST | `/api/v1/projects/{project_id}/permit-cases` | Open Case |
| POST | `/api/v1/projects/{project_id}/permit-cases/from-checklist` | From Checklist — Open a case for each requirement the M18 checklist finds (skips open ones). |
| GET | `/api/v1/projects/{project_id}/permit-cases/{case_id}` | Get Case |
| POST | `/api/v1/projects/{project_id}/permit-cases/{case_id}/actions` | Act — Apply one workflow action. Each action checks its own permission (see |
| POST | `/api/v1/projects/{project_id}/permit-cases/{case_id}/evidence` | Upload Evidence — Upload a file into the document organizer (folder by purpose) and pin it to the |
| POST | `/api/v1/projects/{project_id}/permit-cases/{case_id}/evidence/check` | Check Evidence |
| GET | `/api/v1/projects/{project_id}/permit-cases/{case_id}/history` | History |
| POST | `/api/v1/projects/{project_id}/permit-cases/{case_id}/reminders` | Add Reminder |
| GET | `/api/v1/projects/{project_id}/permit-dashboard` | Dashboard |
| GET | `/api/v1/projects/{project_id}/permit-reminders` | List Reminders |
| POST | `/api/v1/projects/{project_id}/permit-reminders/{reminder_id}/dismiss` | Dismiss Reminder |

## permissions and compliance

| Method | Path | Summary |
|---|---|---|
| GET | `/api/v1/permissions/registry` | Registry |
| GET | `/api/v1/projects/{project_id}/agents/land-legal` | Describe Agent |
| POST | `/api/v1/projects/{project_id}/agents/land-legal` | Call Agent |
| POST | `/api/v1/projects/{project_id}/permissions/checklist` | Make Checklist |
| POST | `/api/v1/projects/{project_id}/permissions/documents` | Register Document |
| GET | `/api/v1/projects/{project_id}/permissions/missing-documents` | Missing Documents — Live report from the current registry, facts and registered documents. |
| GET | `/api/v1/projects/{project_id}/permissions/records` | Records |
| POST | `/api/v1/projects/{project_id}/permissions/verifications` | Verify — Record an authorised officer's verification. This is the only way a requirement |

## physical export

| Method | Path | Summary |
|---|---|---|
| GET | `/api/v1/projects/{project_id}/physical/candidates/{candidate_id}/check` | Check — Model metadata: scale, extents, per-part watertight/printability checks. |
| GET | `/api/v1/projects/{project_id}/physical/candidates/{candidate_id}/miniature.{fmt}` | Export |
| GET | `/api/v1/projects/{project_id}/physical/candidates/{candidate_id}/parts/{part}.stl` | Part Stl |
| GET | `/api/v1/projects/{project_id}/physical/candidates/{candidate_id}/preview.png` | Preview |

## portfolio optimisation

| Method | Path | Summary |
|---|---|---|
| GET | `/api/v1/projects/{project_id}/agents/cost-optimization` | Describe Agent |
| POST | `/api/v1/projects/{project_id}/agents/cost-optimization` | Call Agent |
| POST | `/api/v1/projects/{project_id}/portfolio/optimize` | Optimize — Compare all reviewed alternatives and build minimum-cost, maximum-benefit and |
| GET | `/api/v1/projects/{project_id}/portfolio/runs` | List Runs |
| GET | `/api/v1/projects/{project_id}/portfolio/runs/{run_id}` | Get Run |

## processing

| Method | Path | Summary |
|---|---|---|
| GET | `/api/v1/datasets/{dataset_id}/versions/{version_id}/missing-data` | Missing Data — NoData regions (rasters), null attributes (vectors) or date gaps (series). |
| GET | `/api/v1/datasets/{dataset_id}/versions/{version_id}/quality` | Quality |
| GET | `/api/v1/projects/{project_id}/jobs` | List Jobs |
| GET | `/api/v1/projects/{project_id}/jobs/{job_id}` | Get Job |
| POST | `/api/v1/projects/{project_id}/jobs/{job_id}/cancel` | Cancel Job |
| POST | `/api/v1/projects/{project_id}/jobs/{job_id}/retry` | Retry Job — Re-run a failed or cancelled job with the same parameters and inputs. |
| POST | `/api/v1/projects/{project_id}/preprocess` | Preprocess |

## project versions

| Method | Path | Summary |
|---|---|---|
| GET | `/api/v1/projects/{project_id}/versions` | List Versions |
| POST | `/api/v1/projects/{project_id}/versions` | Create Version |
| GET | `/api/v1/projects/{project_id}/versions/{number}` | Get Version |
| GET | `/api/v1/projects/{project_id}/versions/{number}/diff/{other}` | Diff Versions — Feature ids added/removed/changed going from version `number` to `other`. |

## projects

| Method | Path | Summary |
|---|---|---|
| GET | `/api/v1/projects` | List Projects — Only projects the caller can open: oversight orgs' projects plus memberships. |
| POST | `/api/v1/projects` | Create Project |
| GET | `/api/v1/projects/{project_id}` | Get Project |
| PATCH | `/api/v1/projects/{project_id}` | Update Project |
| GET | `/api/v1/projects/{project_id}/members` | List Project Members |
| POST | `/api/v1/projects/{project_id}/members` | Add Project Member |
| DELETE | `/api/v1/projects/{project_id}/members/{user_id}` | Remove Project Member |

## rainfall and runoff

| Method | Path | Summary |
|---|---|---|
| POST | `/api/v1/projects/{project_id}/rainfall/import` | Import Rainfall — Load a rainfall CSV version into daily observations (replacing an earlier import |
| GET | `/api/v1/projects/{project_id}/rainfall/scenarios` | Rainfall Scenarios |
| GET | `/api/v1/projects/{project_id}/rainfall/stations` | Stations |
| GET | `/api/v1/projects/{project_id}/rainfall/stats` | Rainfall Stats |
| POST | `/api/v1/projects/{project_id}/runoff/estimate` | Estimate |
| GET | `/api/v1/projects/{project_id}/runoff/results` | Results |
| GET | `/api/v1/projects/{project_id}/runoff/results/{result_id}` | Result Detail |
| GET | `/api/v1/runoff/cn-table` | Cn Table |

## reference

| Method | Path | Summary |
|---|---|---|
| GET | `/api/v1/boundaries` | List Boundaries |
| GET | `/api/v1/boundaries/at` | Boundaries At — Administrative units containing a point (point-in-polygon in PostGIS). |
| GET | `/api/v1/boundaries/{boundary_id}` | Get Boundary |
| GET | `/api/v1/datasets` | List Datasets |
| GET | `/api/v1/datasets/{dataset_id}` | Get Dataset |
| GET | `/api/v1/datasets/{dataset_id}/versions/{version_id}` | Get Dataset Version |

## rules and recommendations

| Method | Path | Summary |
|---|---|---|
| POST | `/api/v1/projects/{project_id}/recommendations` | Recommend |
| GET | `/api/v1/projects/{project_id}/recommendations/{result_id}` | Get Recommendation |
| GET | `/api/v1/rule-sets` | List Rule Sets |
| POST | `/api/v1/rule-sets` | Create Rule Set |
| GET | `/api/v1/rule-sets/{kind}/{version}` | Get Rule Set |
| PUT | `/api/v1/rule-sets/{rule_set_id}` | Update Rule Set |
| POST | `/api/v1/rule-sets/{rule_set_id}/retire` | Retire Rule Set |
| POST | `/api/v1/rule-sets/{rule_set_id}/review` | Review Rule Set — A second qualified person approves or rejects. Approval exports the version as a |
| POST | `/api/v1/rule-sets/{rule_set_id}/submit` | Submit Rule Set |

## schedule of rates

| Method | Path | Summary |
|---|---|---|
| GET | `/api/v1/organizations/{organization_id}/rate-adjustments` | List Adjustments |
| POST | `/api/v1/organizations/{organization_id}/rate-adjustments` | Create Adjustment |
| POST | `/api/v1/organizations/{organization_id}/rate-adjustments/{adjustment_id}/verify` | Verify Adjustment |
| GET | `/api/v1/organizations/{organization_id}/rate-schedules` | List Schedules |
| POST | `/api/v1/organizations/{organization_id}/rate-schedules` | Create Schedule |
| POST | `/api/v1/organizations/{organization_id}/rate-schedules/demonstration` | Create Demonstration — The bundled, explicitly labelled DEMONSTRATION rate set. |
| POST | `/api/v1/organizations/{organization_id}/rate-schedules/import` | Import Schedule — Import a CSV / XLSX rate file (columns: code, description, category, unit, rate, |
| GET | `/api/v1/organizations/{organization_id}/rate-schedules/{schedule_id}` | Get Schedule |
| PUT | `/api/v1/organizations/{organization_id}/rate-schedules/{schedule_id}/items/{code}` | Edit Item |
| POST | `/api/v1/organizations/{organization_id}/rate-schedules/{schedule_id}/verify` | Verify Schedule |
| POST | `/api/v1/organizations/{organization_id}/rate-schedules/{schedule_id}/versions` | New Version — Copy a schedule into a new draft version (e.g. a revised SOR) to edit and verify. |

## soil and groundwater

| Method | Path | Summary |
|---|---|---|
| POST | `/api/v1/projects/{project_id}/groundwater/import` | Import Groundwater |
| GET | `/api/v1/projects/{project_id}/groundwater/wells` | Wells — Seasonal depth per well: pre/post-monsoon means, fluctuation, trend, gaps. |
| POST | `/api/v1/projects/{project_id}/infiltration/import` | Import Infiltration |
| POST | `/api/v1/projects/{project_id}/soil-groundwater` | Run |
| GET | `/api/v1/projects/{project_id}/soil-groundwater-reference` | Reference |
| GET | `/api/v1/projects/{project_id}/soil-groundwater/{job_id}` | Summary |

## terrain

| Method | Path | Summary |
|---|---|---|
| POST | `/api/v1/projects/{project_id}/terrain` | Run Terrain |
| GET | `/api/v1/projects/{project_id}/terrain/elevation` | Elevation |
| POST | `/api/v1/projects/{project_id}/terrain/elevation` | Elevation Batch |
| GET | `/api/v1/projects/{project_id}/terrain/products` | List Products |
| GET | `/api/v1/projects/{project_id}/terrain/products/{product_id}` | Get Product |
| GET | `/api/v1/projects/{project_id}/terrain/products/{product_id}/file` | Product File |
| GET | `/api/v1/projects/{project_id}/terrain/products/{product_id}/layer` | Product Layer — Map layer: GeoJSON for contours; for rasters, a PNG overlay URL and its corners. |
| GET | `/api/v1/projects/{project_id}/terrain/products/{product_id}/preview.png` | Product Png |
| GET | `/api/v1/projects/{project_id}/terrain/statistics` | Statistics — Summary of one terrain run: elevation, slope classes, aspect sectors, relief. |

## users

| Method | Path | Summary |
|---|---|---|
| GET | `/api/v1/users/me` | Get Me |
| PATCH | `/api/v1/users/me` | Update Me |
| POST | `/api/v1/users/me/password` | Change Password |

## water storage

| Method | Path | Summary |
|---|---|---|
| GET | `/api/v1/projects/{project_id}/water-storage/candidates/{candidate_id}` | Candidate |
| GET | `/api/v1/projects/{project_id}/water-storage/candidates/{candidate_id}/overlay.geojson` | Overlay — Inundation at full supply and its upper uncertainty extent, for map display. |
| POST | `/api/v1/projects/{project_id}/water-storage/estimate` | Estimate |
| GET | `/api/v1/projects/{project_id}/water-storage/latest` | Latest — Summary of the newest estimate: candidates with their status (no geometry). |
| GET | `/api/v1/projects/{project_id}/water-storage/results/{result_id}` | Get Result |
