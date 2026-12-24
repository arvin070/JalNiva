# Module Status

| # | Module | Status | Updated |
|---|---|---|---|
| 01 | Project Foundation | Implemented, tested | 2026-12-22 |
| 02 | Authentication and RBAC | Implemented, tested (API + browser) | 2026-12-22 |
| 03 | Geospatial database architecture | Implemented, tested against PostGIS | 2026-12-22 |
| 04 | Geospatial data acquisition | Implemented, tested (provider HTTP mocked) | 2026-12-22 |
| 05 | Geospatial preprocessing pipeline | Implemented, tested | 2026-12-23 |
| 06 | Terrain analysis engine | Implemented, tested | 2026-12-23 |
| 07 | Watershed delineation engine | Implemented, tested | 2026-12-23 |
| 08 | Drainage network intelligence | Implemented, tested | 2026-12-23 |
| 09 | Rainfall and runoff estimation | Implemented, tested (charts page not visually checked) | 2026-12-23 |
| 10 | Soil and groundwater analysis | Implemented, tested | 2026-12-23 |
| 11 | Automated candidate site generation | Implemented, tested | 2026-12-23 |
| 12 | Structure recommendation rule engine | Implemented, tested | 2026-12-23 |
| 13 | Multi-criteria decision analysis (AHP + TOPSIS) | Implemented, tested | 2026-12-23 |
| 14 | AI-assisted site ranking + Site Selection Agent | Implemented, tested (no real labels yet) | 2026-12-23 |
| 15 | Natural hazard screening | Implemented, tested | 2026-12-23 |
| 16 | Environmental impact screening + Environmental Risk Agent | Implemented, tested | 2026-12-23 |
| 17 | Land ownership and cadastral analysis | Implemented, tested | 2026-12-23 |
| 18 | Government permission and compliance engine + Land and Legal Agent | Implemented, tested (registry unverified) | 2026-12-23 |
| 19 | Integrated feasibility decision engine | Implemented, tested (rules unreviewed) | 2026-12-23 |
| 20 | Preliminary engineering design workspace + Engineering Design Agent | Implemented, tested (templates unreviewed) | 2026-12-23 |
| 21 | Water storage and recharge estimation | Implemented, tested | 2026-12-23 |
| 22 | Hydrological scenario comparison | Implemented, tested | 2026-12-23 |
| 23 | Parametric 3D visualisation | Implemented, tested | 2026-12-23 |
| 24 | Digital project model and physical export | Implemented, tested | 2026-12-23 |
| 25 | Preliminary Bill of Quantities | Implemented, tested | 2026-12-23 |
| 26 | Construction cost estimation engine | Implemented, tested | 2026-12-23 |
| 27 | Budget optimization engine + Cost Optimization Agent | Implemented, tested | 2026-12-23 |
| 28 | Project execution planning + Execution Planning Agent | Implemented, tested | 2026-12-23 |
| 29 | Government project document organizer | Implemented, tested | 2026-12-23 |
| 30 | Official letter generation (English/Tamil) + Documentation Agent | Implemented, tested (templates unreviewed) | 2026-12-23 |
| 31 | Permission and approval management (workflow, dashboards, evidence) | Implemented, tested | 2026-12-24 |
| 32 | Preliminary DPR generator (site / village / district; DOCX, PDF) | Implemented, tested | 2026-12-24 |
| 33 | Complete frontend dashboard (React, TypeScript, Tailwind, MapLibre, Three.js) | Implemented; type-checked, built, screens checked in a browser against the demo project | 2026-12-24 |
| 34 | Multi-agent assistant (LangGraph, 12 agents, pgvector RAG, EN/TA) | Implemented, tested (deterministic mode; no LLM was run) | 2026-12-24 |
| 35 | Offline field verification PWA (IndexedDB, sync queue, conflicts, decisions) | Implemented, tested; service-worker offline shell not verified in a real browser | 2026-12-24 |
| 36 | System integration, deployment and documentation | Implemented; system test passes; production stack verified on test ports (restore drill not done) | 2026-12-24 |
| 37 | System audit (reports at repository root) | Done: see SYSTEM_AUDIT.md | 2026-12-24 |

Test totals (final run, 2026-12-24): **320 backend passed, 0 failed, 1 skipped** (OCR on a
host without English/Tamil Tesseract data). Tests run against a throwaway PostGIS 3.4 +
pgvector database migrated by Alembic. **15 frontend** tests (Vitest) pass. Ruff and the
TypeScript typecheck are clean. Migrations 0001–0025 apply; `alembic check` reports no
drift. Verified completion per module: [MODULE_COMPLETION_MATRIX.md](MODULE_COMPLETION_MATRIX.md).

## M01: Project Foundation

Monorepo layout; FastAPI app factory; settings; structured JSON logging with request ids;
global error envelope; `/api/v1` versioning; health endpoints; SQLAlchemy + Redis
connectivity; Alembic; React/TS/Vite/Tailwind; Docker Compose with memory limits.
Tests: `test_app_core.py`, `test_health.py`, `frontend/src/api/client.test.ts`.

## M02: Authentication and RBAC

**Delivered**
- Roles: Administrator, District Officer, Civil Engineer, GIS Analyst, Field Surveyor,
  held per organization membership; permission matrix in `core/permissions.py`.
- Invitation-only registration (hashed single-use tokens, 72 h, role-grant limits);
  existing users can accept invitations into further organizations.
- Login with Argon2id, password policy, uniform failure response, lockout after 5 failures.
- JWT access tokens (15 min) bound to a server-side session; rotating httpOnly refresh
  cookie with reuse detection; logout, logout-all, per-session revoke.
- Profiles, password change (signs out other sessions), organizations, memberships
  (role change, deactivate; last Administrator protected), projects and project members.
- Cross-project isolation: non-members get 404; members must belong to the owning org.
- Append-only audit log (DB trigger) with filtered read API.
- `app.cli bootstrap` / `make bootstrap` creates the first platform administrator.
- Frontend: login, invitation registration, protected routes, role-specific navigation,
  members & invitations, audit log, account page. Verified in a browser against the real
  stack (admin login, session restore on reload, invitation → registration, surveyor sees
  reduced navigation and is refused at `/audit`).

**Tests**: `test_security_unit.py` (hashing, JWT tampering/`alg:none`/expiry, policy,
permission matrix), `test_auth_api.py` (22 flows incl. rotation reuse, lockout, cross-project
and cross-organization isolation, audit immutability), `frontend/src/auth/auth.test.ts`.

**Known limits**: no email delivery (invitation links are handed over manually); no MFA;
no rate limiting beyond account lockout; no password reset flow (an Administrator can
re-invite after deactivation).

## M03: Geospatial database architecture

**Delivered**
- GeoAlchemy2 models + migration 0003: projects study area and metric CRS, administrative
  boundaries, hazard zones, datasets, dataset versions (provenance, versioning, quality),
  terrain products, watersheds, drainage lines, land parcels, candidate sites, structures,
  surveys, project versions.
- Point, LineString, Polygon, MultiPolygon in EPSG:4326 with GiST indexes and
  `ST_IsValid` check constraints; metric area/length in the project's UTM CRS.
- Geometry validation (type, bounds, validity with reason, optional deterministic repair).
- GeoJSON layer CRUD with bbox filter and paging; strict per-layer property schemas;
  same-project reference checks; survey verification by a second person.
- Spatial queries: intersects, nearby (geodesic metres), candidate-site context
  (watershed, parcels, hazards, admin units, nearest drainage).
- Boundaries API (list, point-in-polygon), dataset catalogue with restricted-data rules.
- Project versions: checksummed snapshots and feature-level diffs.

**Tests**: `test_geo_unit.py` (validation, repair, UTM selection, metric accuracy),
`test_geodata_api.py` (CRUD, permissions per role, bbox, spatial queries, context,
isolation, DB-level validity constraint, versions/diff, catalogue visibility).

**Known limits**: no GeoJSON import of terrain rasters (produced by later processing
modules); boundaries are written only by the M04 loader; no tiled vector output yet.

## M04: Geospatial data acquisition

**Delivered**
- Upload of GeoTIFF, NetCDF, zipped Shapefile, GeoJSON, KML and CSV for DEM, imagery,
  rainfall, soil, groundwater, LULC, drainage, administrative boundaries and authorised
  cadastral records (restricted, `authorization_reference` required).
- Inspection with GDAL: CRS, extent, resolution in metres, stats, completeness, schema,
  CSV mapping and date range; assumptions recorded as quality flags.
- Content-addressed storage with SHA-256, dedupe, size limit; file download with checksum
  header; restricted-file access audited.
- Download jobs with status/log/result, on-disk HTTP cache, extent from request → project
  study area → Kanniyakumari request envelope (not a boundary).
- Adapters: Copernicus DEM GLO-30 (AWS open data), NASA POWER daily precipitation,
  OpenStreetMap Overpass waterways, Copernicus Data Space Sentinel-2 catalogue search;
  ISRO Bhuvan, India-WRIS and CGWB as upload-with-provenance plus optional downloads from
  operator allow-listed hosts only.
- Loading vector versions into administrative boundaries / project drainage lines.
- Clearly labelled synthetic fixtures for all six formats (`make fixtures`).

**Tests**: `test_ingest_unit.py` (format sniffing, inspection of every format, shapefile
ZIP safety, CSV checks, store dedupe/limits/path traversal, tile naming, provider parsers,
HTTP cache, URL guard, portal status), `test_ingest_api.py` (permissions, each format via
API, dedupe, kind/format mismatch, cadastral rules, file download, Copernicus job + cache,
NASA POWER job with study-area default, failed job reporting, portal refusal, loading).

**Verification status**
- Provider endpoints were exercised only through mocked HTTP; no live call to Copernicus,
  NASA POWER, Overpass or CDSE was made during development. A live smoke test is pending.
- Download jobs run in-process (FastAPI BackgroundTasks); a Celery runner belongs to a
  later module.

**Known limits**: Sentinel SAFE archives are not downloaded or processed (search only);
NASA Earthdata/SRTM not wired (needs authenticated access); NetCDF time dimensions are
recorded as metadata, not split into per-time versions.

## M05–M10 (2026-12-23)

Backend: 187 tests pass against PostGIS (all synthetic data). Migrations 0005–0010 apply,
downgrade and re-apply with no model drift. Async jobs verified in Docker.

- **M05** `processing_jobs` runner (threads; progress, cancel, retry, restart recovery,
  params hash + input checksums + software versions); windowed reprojection, AOI clip,
  grid alignment, resampling, NoData handling/gap fill, unit normalisation; vector repair
  and dedupe; CSV dedupe and gap detection; quality score; outputs stored under
  `storage/processed/`, separate from raw `storage/objects/`.
- **M06** Horn slope (°/%), aspect, hillshade, TRI, local relief, TPI valleys, depressions,
  contours; GeoTIFF/GeoJSON; stats, PNG map layers, point/batch elevation; DEM limitations.
- **M07** PySheds conditioning + D8 flow; exterior NoData (sea) drains out; numba basin
  labelling; auto/user outlets with snapping; nested sub-watersheds, `watershed_links`,
  elevation stats, incomplete-catchment and boundary flags; upstream/downstream queries.
- **M08** Stream extraction, Strahler/Shreve, nodes and segment topology, tracing,
  drainage density, comparison with imported rivers, corridors, screening-only zones,
  threshold sensitivity and uncertainty warnings.
- **M09** Rainfall import, IMD-season statistics, Gumbel extremes, dry/normal/heavy
  scenarios; SCS-CN (TR-55 table, AMC, λ 0.05/0.2) per component; event runoff and
  long-term seasonal availability (75% dependable); no double counting of nested
  watersheds; sensitivity and uncertainty; stored results; "Rainfall & runoff" page.
- **M10** Groundwater/infiltration imports, seasonal well stats; infiltration suitability,
  recharge potential index, partial DRASTIC (D,S,T) vulnerability; IDW only when enough
  well locations, with leave-one-out validation, spread and distance maps; survey-need
  polygons. Indices are not recharge volumes.

Not done yet: visual check of the new frontend charts; ARCHITECTURE.md sections for
M05–M10; live calls to real providers; Celery runner (jobs use in-process threads);
NumPy is pinned below 2.4 because PySheds 0.5 still calls `np.in1d`.

## M11: Automated candidate site generation (2026-12-23)

Backend total: 195 tests pass (8 for M11, including an end-to-end chain through
M05–M10 on synthetic data). Migration 0011 round-trips with no drift.

- Job `candidates` combines: drainage segments + flow accumulation (M08/M07), watershed
  units and completeness (M07), terrain valley indicator and DEM slope (M06), recharge
  potential, infiltration suitability and groundwater depth (M10), runoff per watershed
  unit (M09), land use (LULC raster or vector + class→category map), hazard zones and
  existing structures.
- Types: check dams and percolation tanks (stream-based, sampled along segments every
  `stream_spacing_m`); farm ponds and recharge structures (area-based lattice every
  `area_spacing_m`).
- Constraints: Strahler order, channel/terrain slope, upstream area, recharge and
  infiltration thresholds, groundwater depth, stream distance, land-use allow/deny lists,
  hazard severities, buffer around existing structures, AOI. Every exclusion is counted
  by reason. All rules, weights and distances are configurable (`GET .../candidates/defaults`).
- Per-type minimum separation (greedy, best indicator first), cross-type duplicate removal
  (alternatives recorded), single-linkage clustering with cluster polygons.
- Candidates: IDs (CD-/PT-/FP-/RS-nnnn), coordinates, watershed association, supporting
  evidence with source job/dataset ids, preliminary suitability indicator (0–100) with
  factor breakdown and confidence (share of evidence available), flags
  (`land_status_unverified` always, incomplete catchment, hazard, demonstration data).
- APIs: generate, filterable GeoJSON layer (type, score, cluster, method, bbox, paging),
  detail, summary, clusters; GeoJSON layer files stored as products.
- Indicators are screening ranks only, not engineering, safety or land-availability
  assessments. No map UI for candidates yet (APIs only).

## M12–M17 (2026-12-23)

Backend total: 230 tests pass (35 new). Migrations 0012–0015 round-trip with no drift.
Docker image rebuilt; rules and ML verified inside the container. All test data synthetic.

- **M12** Versioned rule files (`app/rules/structure_recommendation/2026.1.json`,
  provisional, unreviewed) for check dams, farm ponds, percolation tanks, recharge pits,
  recharge trenches, contour bunds. Explainable engine: suitable / conditionally suitable /
  insufficient data / not suitable, with supporting reasons, rejection explanations,
  missing parameters, limitations and objective alignment. Engineer workflow: draft →
  submit → review by a different person (`rules:edit`, `rules:review`) → approved versions
  exported as files under `storage/rules/`. Every output carries the "not an approved
  design" banner.
- **M13** AHP (eigenvector, CI/RI/CR) and TOPSIS (vector or min–max), nine criteria,
  provisional default weights labelled as such, mandatory exclusions kept separate (M12,
  M15, M16, M17 and user exclusions), worst-value filling and low-coverage criterion
  dropping (reported), criterion contributions, ±% weight sensitivity, recalculation API.
- **M14** Feature pipeline over M06–M17 outputs; verified outcome labels only
  (field inspection, monitoring record, completion report, independent evaluation;
  rule-generated labels refused); Random Forest / XGBoost with spatially blocked group
  k-fold CV, feature importance and SHAP; M13 is the default baseline; ranking returns
  score, evidence completeness, uncertainty, rejection reasons and field checks.
  Demonstration labels only with an explicit flag in development/test, and such models
  are permanently marked. Site Selection Agent (tool interface, no LLM configured).
  No real outcome labels exist yet, so no real model has been trained.
- **M15** Eight hazards from authorised hazard maps (new `hazard` dataset kind + loader,
  map footprint coverage), terrain indicators (height above stream, slope, LS factor,
  upstream LS for sedimentation, downstream built-up exposure) and rainfall records
  (CV, Gumbel / IMD classes). Missing evidence → `unknown`, never `low`. Screening status,
  unresolved hazards and recommended investigations.
- **M16** Environmental layers (new `environmental` dataset kind + loader), versioned
  rules with legal references and effective date, footprint / upstream-only inundation /
  access-route intersections, affected areas, risk score, blocking flags, missing-layer
  flags, Environmental Risk Agent. Never issues clearance.
- **M17** Authorised cadastral import (survey no., subdivision, village, taluk,
  district, classification, ownership category, dispute flag) with explicit category
  mapping (unmapped → unknown; nothing inferred from imagery); owner details in a
  restricted column shown only with `land:pii_read` (audited); parcel intersections with
  footprints, inundation and access routes; affected area per parcel, land requirement,
  verification checklists, acquisition-risk flags, land feasibility; feeds M12 and M13.

Not done: ARCHITECTURE.md sections for M05–M17; frontend screens for M11–M17 (APIs only);
real outcome labels for M14; no LLM planner behind the agent interfaces.

## M18: Government permission and compliance engine (2026-12-23)

Backend total: 235 tests pass (5 new). Migration 0016 round-trips. Image rebuilt.

- Permission registry as a versioned rule set (`app/rules/permission_registry/2026.1.json`,
  kind `permission_registry`), authored and approved through the existing rule-set
  workflow (draft → review by a second person → approved file).
- Each rule: applicability conditions, department (Panchayat, Revenue, Water Resources,
  Rural Development, Forest, Environment), officer designation, required documents,
  official source, jurisdiction, effective date, dependencies. Validation refuses a
  "verified" rule without a named official instrument, unknown facts and dependency cycles.
- **Seed content is an unverified template**: 9 potential requirements. Instruments are
  named only where the governing law is known (Forest Conservation Act 1980, Wild Life
  Protection Act 1972, Wetlands Rules 2017, CRZ Notification 2019, RFCTLARR Act 2013,
  TN Panchayats Act 1994, MGNREGA 2005); the government-land and WRD rules have no source
  and say so. Designations end in "(verify)". No contacts, fees, timelines or statuses.
- Facts from M12/M16/M17 plus project inputs (with source). Applicability is applicable /
  not applicable / undetermined (missing facts never drop a rule).
- Project checklists with dependency order and "waiting on" prerequisites; document
  register (checked against the rule's required documents) and live missing-document
  report; officer verification (`compliance:verify`: Administrator, District Officer) with
  evidence reference — the only way an item becomes obtained / not required. Audited.
- Land and Legal Agent: permission_checklist, missing_documents, next_steps, land_summary
  (no personal data).

Before real use: a revenue/legal officer must confirm or replace each template rule,
add sources for the two unsourced rules, and approve a registry version.

## M19: Integrated feasibility decision engine (2026-12-23)

- Combines M12 engineering rules, M15 hazards, M16 environment, M17 land, M18 permissions
  and the M13/M14 score using versioned decision rules (`feasibility_decision` 2026.1,
  provisional; hard constraints, critical hazards per structure, score threshold).
- Fixed decision order; the score is used only in the last step, so it can never
  override a critical hazard or restriction: excluded by verified constraint →
  insufficient data → further investigation → conditionally suitable → recommended for
  field verification.
- A constraint excludes only when its evidence is verified: an officer's rejection (M18),
  disputed parcel from a non-demo authorised dataset (M17 now records each parcel's
  source dataset version), blocking overlap from a non-demo layer (M16), or M12 failure on
  engineer-supplied parameters. Otherwise it becomes further investigation.
- Output per candidate: status, explanation, unresolved issues (severity, source, action),
  evidence references, missing evidence, and nearby alternatives with equal or better status.
- APIs: `POST /projects/{id}/feasibility/evaluate`, `GET /feasibility/{result_id}`,
  `POST /feasibility/compare` (ordered by status first, then score; lists fields that differ).

## M20: Preliminary engineering design workspace (2026-12-23)

Backend total: 243 tests pass (8 new across M19/M20). Migration 0017 round-trips.

- Versioned conceptual templates (`design_template` 2026.1, provisional) for check dam,
  farm pond and percolation tank: fields grouped as site geometry, survey measurements,
  materials, foundation and conceptual dimensions, with plausibility ranges.
- Every input carries a value, unit and source (field survey, lab test, engineer
  judgement, GIS estimate, record). Units are converted to SI; wrong-dimension units and
  implausible values are refused. Survey/foundation values from GIS estimates block review.
- Calculations are documented with method and reference. Geometric ones (section area,
  volumes, average-end-area storage, prismoidal pond volume) always run; engineering ones
  (weir discharge with engineer-chosen coefficient) run only from an engineer-approved
  template version. No dimension is ever generated; consistency checks flag e.g. a weir
  higher than the surveyed banks.
- Scaled SVG cross-sections stamped "CONCEPTUAL — NOT FOR CONSTRUCTION".
- Design records with revision history (changed fields, notes), alternatives in groups
  with comparison, workflow draft → submitted → concept_reviewed / changes_requested /
  rejected. Reviewer needs `design:review` and must not have authored any revision.
  "Concept reviewed" is explicitly not a construction approval or safety certificate.
- Engineering Design Agent: template_fields, completeness_report, derived_quantities,
  compare_alternatives, review_status.

## M21–M25 verification (2026-12-23)

Verified against PostgreSQL/PostGIS: migrations 0018 and 0019 apply, round-trip and pass
`alembic check`; backend suite 260 passed, none skipped; frontend tsc, 9 Vitest tests and
build pass; images rebuilt, stack running at migration 0019_boq.

Changes found during verification:
- M22: the "normal" scenario falls back to the M09 median when a result has no "normal"
  percentile (stated in its basis).
- M25: manually entered quantities no longer keep the "must be entered manually" flag.
- M20: a concept-reviewed design can now be revised; the edit creates a new revision,
  returns the design to draft and records the superseded review in the audit log. This
  is what lets M25 BOQs go stale and recalculate when the design is re-reviewed.

New dependencies: trimesh, openpyxl, fpdf2, lxml (backend); three (frontend).
Blender is optional (not installed here): `/viz/.../render.png` returns 503 without it.

## M21: Water storage and recharge estimation

- Water level only from an M20 design in status `concept_reviewed` (weir height, highest
  storage contour, or pond depth); none is ever assumed.
- DEM cells upstream of and connected to the site (M07 flow model) below DEM bed + design
  depth → elevation–area–volume curve, depth distribution, surface area, gross storage.
- Usable storage only with a sourced dead-storage depth; available runoff = M09 seasonal
  runoff depth × site catchment; seasonal daily water balance with evaporation and
  percolation only when rates are supplied with their source; estimated recharge range.
- Uncertainty: water level ± DEM vertical error (supplied, from metadata, or an
  explicitly flagged ±2 m default); limitations for coarse terrain, search-limit reach,
  demo data. Affected parcels (category, no personal data) and GeoJSON overlays.
- Farm ponds use the reviewed excavation geometry (no DEM storage).

## M22: Hydrological scenario comparison

- Scenarios: baseline (75 % dependable), dry, normal, heavy (M09 percentiles) and
  future rainfall sensitivity (runoff × (1 + elasticity × Δ%), labelled "not a climate
  projection").
- Structures linked through the flow model (incremental catchments, downstream
  structure); daily cascade water balance before/after works with per-day and global
  mass-balance checks; downstream availability, upstream retention, spill days, cascade
  and weir-capacity overflow indicators.
- Daily inflow follows the representative year's daily rainfall when observations exist.
- SVG charts (storage small multiples, before/after bars), comparative GeoJSON map.
- Specialist hydraulic results (HEC-RAS etc.) imported with software, modeller and the
  modeller's validation statement; reviewed by someone other than the importer; always
  labelled "external; not produced or validated by JALNIVA".

## M23: Parametric 3D visualisation

- trimesh scene from the M21 estimate: terrain mesh (DEM), water surfaces at 25/50/75/100 %
  of the reviewed depth, check dam / embankment prism or pond excavation from M20
  parameters, D8 drainage path, inundation boundary, affected parcels, existing structures.
- GLB and glTF exports with the conceptual label in asset.extras/copyright; terrain
  cross-section API; optional Blender still render.
- Web viewer (Three.js, `/model`): orbit/zoom, layer toggles, before/after, water-level
  slider, cross-section clipping plane, measurement, vertical exaggeration.

## M24: Digital project model and physical export

- `/digital-model`: sites with design alternatives, storage, BOQs, surveys, model links,
  scenario runs, project versions, existing structures, layer list and a sorted timeline;
  `/digital-model/measure` geodesic lengths/areas and DEM profiles. Viewer shows the
  timeline, alternative designs and measurement.
- Miniatures in mm: watertight terrain block, detachable structure insert in a carved
  slot, detachable water-level plate in a recess, display base; configurable scale,
  vertical exaggeration, clearance, minimum feature; repair pass and per-part
  watertight/winding/volume/thickness checks; thin structures thickened and recorded.
- STL per part, 3MF assembly, ZIP with metadata.json, README and PNG preview. Labelled
  "DEMONSTRATION MINIATURE — not a construction specification".

## M25: Preliminary Bill of Quantities

- `boq_template` rule set (provisional) for check dam, farm pond and percolation tank,
  across all nine categories. Formulas use reviewed M20 inputs and calculations; every
  coefficient has no default and must be supplied with its source.
- Items record quantity, unit, formula, inputs used with sources, assumptions, source
  design revision; missing inputs, manual-required items, overrides and inputs from
  GIS estimates / engineer judgement are flagged. Optional rates only with a source.
- Editable: parameters, overrides with reasons, manual items; submit → review by someone
  other than the author. Stale when the design changes; recalculated automatically when
  the design is concept-reviewed again, or on request. CSV, Excel and PDF exports.

## M26: Construction cost estimation engine

- **Schedule of Rates database** (migration 0020): versioned `rate_schedules` per
  organization series, with type `government_sor` (needs the issued document and its
  order/reference; item numbers per rate), `local_quotation` (needs supplier business name,
  quotation date and validity) or `demonstration`. Import as JSON or CSV/XLSX upload (file
  name, SHA-256 and size are kept). Draft → verified by someone other than the importer
  (`rates:verify`: Administrator, District Officer); verifying a later version supersedes
  the earlier one. Verified schedules are immutable; edits go into a new version, and
  every edit to an item keeps its reason and old/new values.
- **No invented rates**: the system holds no rates of its own. The bundled demonstration
  set (`costing/demo_rates.json`) has round illustrative numbers labelled DEMONSTRATION on
  every item, line, chart and estimate. It can never be verified, and an estimate that uses
  it cannot be marked reviewed.
- **Regional adjustments** (`rate_adjustments`): factors for a target region, optionally
  limited by base region, category and schedule type, with effective dates, a source and
  separate verification. Rates also carry `unit_qty` (e.g. per 10 m³), and units are
  normalised. A rate in another unit is never used.
- **Estimates** priced from an M25 BOQ: every line maps explicitly to a rate (nothing is
  matched automatically), with alternatives. Costs are split into materials, labour,
  machinery, transport, composite civil works, land, mitigation and other, then
  contingency (sourced %, works only), maintenance and lifecycle. Land comes from a
  supplied area or M21 affected-parcel areas (expected to upper range), aggregated by
  ownership category with no personal data.
- **Low/expected/high**: sourced quantity ranges (surveyed vs unverified lines) × the
  lowest/primary/highest rate in the same unit. These are not statistical bounds.
- **Lifecycle**: present value over the design life at a sourced real discount rate, with
  annual maintenance (% of works or an amount) and periodic costs.
- Possible double counting (composite rates that include separately priced labour or
  machinery) is warned of, never resolved automatically. Rates not in force on the price
  date, unverified or superseded schedules, and unverified adjustments are flagged.
- **Calculation history**: each run is stored in `cost_calculations` with its inputs and a
  snapshot of every resolved rate. Estimates report as stale when the BOQ, a schedule's
  status or a rate changes. Submit → review by a different `design:review` holder.
- SVG cost breakdown (bars with low–high ranges) and lifecycle (present-value line with
  band) charts.
- Tests: `tests/test_costing.py` (7 unit tests + the API workflow against PostGIS).
- Verified 2026-12-23: migration 0020 applies, downgrades to 0019 and re-applies, and
  `alembic check` reports no drift; backend suite 268 passed, none skipped; frontend tsc
  and 9 Vitest tests pass.

## M27: Budget optimization engine and Cost Optimization Agent

- `POST /projects/{id}/portfolio/optimize` (District Officer, Administrator:
  `project:update`). Inputs are entered by officers:
  - the budget, with its allocation source;
  - budget basis (capital or lifecycle) and cost scenario (expected or high);
  - the benefit scenario and metric (water captured or recharge);
  - an optional conservation target;
  - priority villages, either preferred (weighted) or required;
  - households per village and the villages each site serves, each with a source;
  - mandatory constraints: sites that must be included or excluded, a maximum number of
    sites, allowed feasibility statuses, an environmental-risk limit, a land-feasibility
    minimum and a cost-per-m³ limit;
  - weights for the balanced portfolio.
- Every concept-reviewed design is one alternative (several designs at one site are
  alternatives, of which at most one is funded). Each draws on stored results:
  - standalone benefit and catchment runoff from M21;
  - catchment links from M22;
  - capital and lifecycle cost from M26;
  - feasibility status and open issues from M19;
  - environmental risk from M16 and land feasibility from M17.
  Readiness is the share of four recorded checks. An alternative missing any value it
  needs is excluded and the reason is stated. Demonstration costs are refused unless the
  officer allows them, and the run is then labelled DEMONSTRATION.
- **Shared upstream runoff**: for every site, the structures in its catchment (itself and
  everything upstream) can together conserve at most that catchment's runoff. Water is
  therefore counted once, and the deduction is reported.
- **Solver**: a mixed-integer programme solved with OR-Tools SCIP (single thread, so the
  same inputs always give the same result). It produces three portfolios:
  - maximum benefit (with lowest cost as the tie-break);
  - minimum cost to reach the target (the officer's target, else 80% of the maximum);
  - balanced (normalised weighted score; the weights are reported).
  Households are counted once per village. Constraints that cannot all be met are
  diagnosed.
- **Output** for each portfolio:
  - the selected projects with their reasons;
  - every rejected alternative with its reasons (same site, over the remaining budget,
    the effect of forcing it in, shared runoff);
  - the excluded alternatives with their screening reasons;
  - remaining budget, water conserved, lifecycle cost per m³, households and priority
    villages covered, and mean readiness, land feasibility and environmental risk.
  - A comparison table lists every alternative.
  - Runs are stored (`AnalysisResult` kind `portfolio_optimization`; no migration).
- **Cost Optimization Agent** (`/projects/{id}/agents/cost-optimization`) has four tools:
  `compare_portfolios`, `explain_alternative`, `shared_runoff` and `budget_what_if`. The
  what-if re-runs the optimiser without saving anything. The agent never allocates
  funds or invents figures.
- Dependency added: `ortools` (Apache-2.0, runs locally).
- Tests: `tests/test_portfolio.py` has 5 optimiser tests and 1 API and agent workflow
  test.
- Verified 2026-12-23: backend suite 274 passed, none skipped; ruff clean; 9 Vitest tests
  pass. The rebuilt backend image includes OR-Tools 9.15 (SCIP available); `alembic
  check` reports no drift.

## M28: Project execution planning and Execution Planning Agent

- `execution_template` rule set 2026.1 (provisional) covers check dams, farm ponds and
  percolation tanks. It defines:
  - the work breakdown and its dependencies;
  - procurement tasks and inspection milestones;
  - the budget stage each task belongs to;
  - maintenance activities.
  Outputs, crews, lead times, calendars and intervals have no defaults; officers enter
  them with their sources.
- Plans are built from the BOQ of a concept-reviewed design (M25), optionally with an M26
  estimate for the cash flow. The schedule is a calendar-aware critical path:
  - working days and holidays;
  - restricted (e.g. monsoon) months for season-sensitive work;
  - labour availability by month and machines available;
  - each task waits for its budget stage's release date.
  It reports early and late dates, total float, the critical path and a procurement
  schedule (order-by and needed-by dates). It also gives monthly crew and machine needs
  with an over-allocation check against the labour pool (no automatic levelling), and a
  cash flow against cumulative releases. Missing inputs are flagged, never assumed.
- **Readiness gates**, evaluated live. A construction task is ready to start only when
  all of these are recorded:
  - officer verification of every applicable M18 permission requirement;
  - technical sanction and administrative approval;
  - release of the task's budget stage;
  - completion of its predecessors.
  Officers (`compliance:verify`) record approvals and inspections; marking a task
  started is refused while it is blocked. Revoking a record blocks dependent tasks again.
- Gantt chart (SVG): critical tasks, float, milestones, restricted months shaded, status.
  The maintenance calendar (JSON and iCalendar `.ics`) runs from completion
  (the completion inspection, else the planned finish) for the design life. It schedules
  before and after the restricted season and at the given intervals.
- Plans go stale when the BOQ changes and can be regenerated. Execution Planning Agent
  tools: `critical_path`, `task_readiness`, `procurement_schedule`, `resource_peaks`,
  `maintenance_calendar`.
- Migration `0021_execution_documents`. Tests: `tests/test_execution.py` (9).

## M29: Government project document organizer

- The 12 standard folders (01 Project Summary … 12 Approval Records) are created per
  project, with an "00 Unfiled" view for documents the classifier could not place.
- Upload: content-addressed storage with SHA-256, an optional expected checksum, and
  version control (new versions with notes; identical files refused). Checksums can be
  re-verified at any time, and tampering is reported as MISMATCH.
- Extraction: PDF text (pypdf); OCR of image-only PDF pages and of images with Tesseract
  (English and Tamil; status reported when unavailable); DOCX, XLSX and text formats.
  Metadata: PDF info, DOCX properties, image EXIF date, camera and GPS.
- Keyword classification (`document_organizer` rules, English and Tamil) gives a
  confidence level, the matched words and alternatives. A folder or type given by the
  user takes precedence.
- Access levels:
  - `project`: all project members;
  - `restricted`: no field roles; the default for 05 Land Records;
  - `officers`: Administrators and District Officers.
  Restricted documents cannot be listed, searched, downloaded or exported by others.
- Full-text search (PostgreSQL `simple` configuration plus substring match) with
  snippets; a document index (JSON or CSV); ZIP export of everything or one folder, with
  `index.csv`, `manifest.json` and checksums.
- Officer packages (technical review, land verification, environmental review,
  administrative approval, budget sanction; designations marked "(verify)"):
  - the documents included;
  - missing required attachments, including ones that exist but the user cannot read;
  - M18 permission records with no file;
  - ZIP export with a README.
- Uploads, downloads, exports and verifications are audited; documents are archived,
  never deleted. New permission `document:upload` (all roles).
- Tests: `tests/test_documents.py`. 4 run on the host; 1 OCR test skips on the host
  because its Tesseract has no English data. OCR of English and Tamil text was checked
  in the Docker image.

## M30: AI-assisted official letter generation and Documentation Agent

- `letter_template` 2026.1 (provisional; wording and Tamil to be reviewed by the office)
  covers the 8 requested letter types in English and Tamil. Each letter has from, to,
  reference number and date, subject, references, salutation, proposal (project and
  location), justification, requested action, annexures, closing and copy-to.
- Fields are filled from project records, each with its source and one of five states:
  - verified: reviewed design, reviewed estimate, officer-recorded sanctions;
  - recorded: project, site, coordinates, boundary layer;
  - entered: typed by the drafter;
  - unverified: model estimates, screenings and unreviewed estimates, printed with a
    "TO VERIFY" marker;
  - missing: printed as a "MISSING: …" marker, never invented.
  Costs priced with demonstration rates count as missing. Suggested annexure types not
  attached are listed.
- **Workflow**: draft → in review → reviewed (by someone other than the drafter; all
  missing items completed; TO VERIFY values acknowledged) → authorised (`letter:authorize`,
  not the drafter; text frozen) → dispatch recorded (the unsigned authorised text is filed
  in 10 Official Correspondence). The system never signs, seals or sends; exports carry a
  DRAFT or UNSIGNED banner and a signature-block note.
- DOCX (python-docx; highlighted gaps) and PDF (fpdf2 with HarfBuzz text shaping and Noto
  Sans or Noto Sans Tamil) export.
- Documentation Agent tools: `letter_missing_information`, `suggest_annexures`,
  `search_documents`, `package_status`, `letter_status`.
- New permissions `letter:draft` (Administrator, District Officer, Civil Engineer) and
  `letter:authorize` (Administrator, District Officer). Tests: `tests/test_letters.py` (5).
- Dependencies added: `pypdf`, `python-docx`, `uharfbuzz`. The Docker image now
  installs `tesseract-ocr` with English and Tamil data, `poppler-utils` and
  `fonts-noto-core`.

## M28–M30 verification (2026-12-23)

- Backend suite: 292 passed and 1 skipped (the OCR test; the host Tesseract has no
  English data). Ruff, TypeScript and the 9 Vitest tests are clean.
- Migration `0021_execution_documents` applies, downgrades to 0020 and re-applies;
  `alembic check` reports no drift.
- In the rebuilt image, OCR read English and Tamil text from an image, and the Noto fonts
  were found.
- Tamil and English letter PDFs were rendered and inspected: shaping, wrapping and
  missing markers are correct.


## M31: Permission and approval management (2026-12-24)

- A **permission case** follows one M18 registry requirement for one candidate site, or
  project-wide, through the workflow. Cases are opened from the M18 checklist (skipping
  ones already open) or one at a time. A project-wide case must say why it applies.
- **Stages**: preparing → internal review (or returned) → cleared for submission →
  submission recorded → department verification recorded → objection → resubmission or
  document revision → decision recorded → decision verified. A case can be withdrawn, and
  a verified decision can be reopened. `GET /permits/workflow` lists every action, its
  allowed stages and its permission.
- **Gates**:
  - internal review needs every required document attached (pinned file) or registered
    in M18 (shown as "reference only");
  - the internal reviewer must differ from the preparer, and be the assigned reviewer
    if one is set;
  - dates of submissions, objections and orders cannot be in the future;
  - submission waits for prerequisite permissions (registry `depends_on` that apply to
    the scope, plus manual case dependencies; cycles refused). Only an officer can
    override this, and must give a reason;
  - a decision needs an order reference, date, issuing designation and at least one
    attached order document; conditional grants must list conditions;
  - verification needs `compliance:verify`, a different person from the recorder, and a
    passing re-check of every order file's SHA-256.
- **Internal vs official**: every case shows `internal_stage` (labelled internal) and
  `official_status` separately. `official_status` stays "no official decision on
  record", or "recorded, awaiting verification", until a verified decision with evidence
  exists. Verification writes an M18 `ComplianceVerification`, so M18 and the M28
  readiness gates use it. Reopening writes "information_requested" and blocks them again.
- **Evidence**: files are uploaded into the M29 organizer (folder chosen by purpose; for
  example, decision orders go to 12 Approval Records) or existing documents are cited.
  Each link pins the document version and its checksum. `POST …/evidence/check`
  re-verifies them.
- **Assignment, deadlines, remarks, reminders**:
  - assignee (`permit:manage`), reviewer (`permit:review`), authority designation and
    office;
  - target submission, department response and objection response dates, each needing
    a stated source (no statutory periods are assumed);
  - remarks from any project member;
  - in-app reminders: computed overdue / due soon / no date set / action needed, plus
    manual reminders that can be dismissed. Nothing is sent outside the platform.
- **Status history and audit**: every action appends a `permit_events` row with a
  per-case SHA-256 hash chain (`GET …/history` re-verifies it) and an `audit_logs` entry.
  Database triggers refuse UPDATE and DELETE on `permit_events` and `permit_evidence`;
  rows go only when their project is deleted.
- **Dashboard** (`GET /projects/{id}/permit-dashboard?as_of=`):
  - totals and counts by internal stage, with mean and maximum days in stage;
  - verified official decisions by outcome;
  - pending permissions and missing documents;
  - bottlenecks: overdue cases, the longest in stage, cases holding up others (direct and
    indirect), prerequisites with no case, decisions awaiting verification, open
    objections, unassigned cases;
  - per responsible department: open, with the department, objections, overdue,
    awaiting verification, missing documents, days with the department, authorities.
- New permissions `permit:manage` and `permit:review` (Administrator, District Officer,
  Civil Engineer). Recording and reopening verifications stays `compliance:verify`.
- Migration `0022_permits`: `permit_cases`, `permit_events`, `permit_evidence`,
  `permit_reminders`, plus the immutability triggers.
- Tests: `tests/test_permits.py` (5).
- Known limits: no screens yet (API only); authority designations come from the
  provisional M18 registry and are marked "(verify)".

## M32: Preliminary Detailed Project Report generator (2026-12-24)

- Three scopes, from one compiler:
  - **site**: one candidate;
  - **village**: the candidates inside a loaded village boundary;
  - **district**: every candidate in the projects of the same district that the user
    can read.
- **Sections**: the 19 requested sections, in order. Each is filled only from stored
  records of M05–M31, and every section lists the records it cites. Anything absent is
  written as a yellow "Not available: …" gap, never estimated.
- **Labels**: demonstration datasets, demonstration rates and demonstration boundaries
  are labelled in red. Designs carry "does not certify safety". Permissions show
  internal stage and official status separately (M31).
- **3D illustrations**: the M24 terrain-model preview, stored with its checksum. When
  inputs are missing, the section shows a gap instead.
- **Versioning**: every compile is an immutable version with a content SHA-256. Earlier
  unapproved versions become superseded; an approved version stays exportable. Exports
  re-check the checksum and refuse tampered content.
- **Review**: draft → in review → approved / returned. The reviewer needs
  `report:approve` (Administrator, District Officer) and must differ from the compiler
  and the submitter. Approving content that uses demonstration data needs a note that
  acknowledges it.
- **Exports**: DOCX (python-docx) and PDF (fpdf2, Noto Sans, Tamil fallback). Every page
  of an unapproved version says "PRELIMINARY DRAFT — NOT APPROVED". Approved versions
  say "not a technical sanction or administrative approval".
- **Inputs**: objectives and beneficiaries are entered with a source (`PUT …/inputs`).
- Permissions `report:draft` (Administrator, District Officer, Civil Engineer) and
  `report:approve`. Migration `0023_dpr`. Tests: `tests/test_dpr.py` (2). The PDF layout
  was rendered and inspected.

## M33: Complete JALNIVA frontend dashboard (2026-12-24)

- **Shell**: navy sidebar grouped into Overview, Analysis, Planning, Governance and
  Administration, filtered by role permissions. A project selector sits in the header.
  The layout is responsive (the menu collapses below `lg`), with a skip link, focus rings
  and status pills that always carry an icon and a text label, never colour alone.
- **Screens**, all reading live API data; no statistic is hardcoded:
  - **Login and project selection**: the existing pages, plus the header picker.
  - **District overview**: projects by district, live layer counts, analyses on record,
    cost estimates (demonstration rates flagged), DPRs, permission workload.
  - **GIS map and layers**: MapLibre map with layer toggles, opacity, feature counts,
    per-layer errors (for example, a restricted layer refused to field roles), click
    details, site search, a legend and the dataset catalogue.
  - **Watershed explorer**: units, upstream/downstream tracing, runoff results.
  - **Suitability heatmap**: score-weighted density (single-hue ramp), structure and
    score filters, the stored MCDA ranking with its warnings and exclusions.
  - **Candidate comparison**: up to four sites across M12–M21 results; missing
    analyses are shown as such.
  - **Risk and land**: M15/M16/M17 per site, counts by status, the parcel table.
  - **Engineering workspace**: design inputs with sources, derived values, drawing,
    BOQ, cost charts, Gantt chart.
  - **3D viewer**: the existing Three.js page, now using the shared project choice.
  - **Budget optimisation**: runs, the three portfolios with budget-used meters and
    reasons, alternatives with exclusion reasons, a new-run form.
  - **Documents**: folders, upload, full-text search, checksum re-check, download,
    officer packages, ZIP export.
  - **Permission tracker**: dashboard (stages, departments, bottlenecks, missing
    documents), cases, stage-specific actions, hash-chain status and history. The
    official status is shown separately.
  - **Reports**: compile site, village or district DPRs; submit, review, approve or
    return; DOCX and PDF export; contents with gaps marked.
  - **Field verification**: survey map and table, officer verification, sites still
    to visit.
- **Backend additions**:
  - `GET /projects/{id}/analysis-results[/kinds|/latest|/{id}]`, read-only listing of
    stored results;
  - `design_record_id` added to the execution-plan list.
- **Other changes**: `maplibre-gl` and `@types/geojson` added. The basemap is
  OpenStreetMap raster tiles with attribution, configurable through
  `VITE_BASEMAP_TILES`, and can be switched off for offline use. The structure-type
  palette was checked with the dataviz validator (all checks pass). Vitest: 11 tests.
- **Fixed during browser checks**: MapLibre stalled after React's development
  double-mount (fixed with `maplibregl.prewarm()`); design completeness was misread;
  negated statuses such as "not_verified" showed a good tone.
- **Known limits**:
  - The large MapLibre and Three.js bundles are lazy-loaded.
  - Village and service-area inputs for optimisation, and assignment or dependency
    editing for permits, are API-only.
  - No end-to-end browser test suite (screens were checked by hand against the demo
    project).

## M34: Multi-agent intelligence system (2026-12-24)

- **Orchestrator** (`assistant/graph.py`): a LangGraph `StateGraph` with nodes
  understand → plan → authorise → execute → compose → verify.
  - **Routing** is rule-based (English and Tamil keywords and entities: site codes,
    rupee amounts in lakh/crore including inflected Tamil, structure and letter types).
  - A configured LLM is asked only when the rules are unsure, and only an intent from
    the fixed list is accepted.
  - **Plans** are fixed per intent, mapping to typed agent tools; there is no free-form
    tool use.
- **12 agents**:
  - Orchestrator.
  - Geospatial (new): layer summary, site location, sites in a village.
  - Hydrology (new): runoff summary, site storage.
  - Site Selection.
  - Environmental Risk.
  - Land and Legal: adds sites by land status and permission status (from M31).
  - Engineering Design.
  - 3D Modelling (new): model for site.
  - Cost Optimization.
  - Execution Planning.
  - Documentation: adds `draft_letter`.
  - Verification (new).
- **Calculations**: all tools call existing module services; engineering, hydrology and
  cost figures are never computed by the assistant.
- **Tool permissions**: each tool declares a project permission and whether it writes.
  The authorise step refuses tools the role lacks. Write tools (only `draft_letter`, which
  creates a DRAFT) run only when the request sets `allow_actions`. Nothing is sent,
  signed, approved or deleted.
- **Verification Agent**: checks that every number and site code in an answer appears
  in the tool outputs (rounding, lakh and crore display allowed), that citations resolve
  to this project, and that demonstration data is disclosed. A language-model
  rephrasing that fails is discarded and the deterministic answer is kept (tested with
  an injected hallucination).
- **LLM provider** (`assistant/llm.py`):
  - `LLM_PROVIDER=none` (default) gives deterministic answers.
  - `ollama` runs a local model (suggested: a small multilingual one such as
    `qwen2.5:3b`).
  - `openai_compatible` uses any `/v1/chat/completions` server.
  - Timeouts and failures fall back silently to the deterministic answer. **No model was
    run during development or tests**: rephrasing quality in English or Tamil is
    unmeasured.
- **RAG**:
  - Store: pgvector (HNSW cosine index) over chunks of active M29 documents, with
    access levels copied and filtered by the asker's role before ranking (tested: a
    restricted land document is never returned to a field surveyor).
  - Embedder: a deterministic local hashing embedder (word plus character trigram, 256
    dimensions; works for Tamil script). It is lexical, not semantic, and says so in
    every answer.
  - The index updates incrementally on use.
- **English and Tamil**: language detected from script, Tamil answer templates.
  **The Tamil wording is provisional** and is labelled so in every Tamil answer.
- **Conversations**: history (private to the asking user), structured output (intent,
  entities, per-tool data, retrieval, citations, warnings, verification, LLM use,
  actions taken) and an execution trace per message. Each question is audit-logged.
- **Endpoints**: `GET /assistant/agents`; `POST /projects/{id}/assistant/ask`;
  conversations list and detail; `POST …/assistant/index`; `GET …/assistant/search`.
  Frontend: Assistant screen with sources, trace and an allow-actions switch.
- **Infrastructure**:
  - `infrastructure/postgres/Dockerfile` adds pgvector 0.8.0 to PostGIS 16/3.4. The
    DB container was rebuilt; data was kept.
  - Backend and migrate now share one image.
  - New libraries: `langgraph`, `pgvector`. Migration `0024_assistant`.
- Tests: `tests/test_assistant.py` (16).
- **Example questions on the demo project**: all six answer, and each answer is
  verified. Honest results on the synthetic data:
  - "this village" covers the whole project, because no village is selected;
  - private land: none found, 12 unknown (no parcel layer);
  - the letter is drafted only with actions allowed.
- **Fixed during M34**: a real cross-module bug. M09 stored seasonal runs as
  `runoff_season` while M21, M22 and M32 read `runoff_seasonal`; M21's test fixture had
  hidden it. M09 now stores `runoff_seasonal`, readers accept both, and a regression test
  was added.

## M35: Offline-capable field verification application (2026-12-24)

- **Server** (`field/service.py`, `/projects/{id}/field/...`):
  - **Assignments** (`field:assign`: Administrator, District Officer, Civil Engineer) to
    members who can submit surveys.
  - **Submissions**: client UUIDs, with sections gps, measurements, soil, stream,
    land_remarks, community_feedback (groups, not names), hazards, recommendation
    (engineers only) and notes. Every value is validated: GPS needs latitude, longitude,
    accuracy, capture time and source (device or manual); measurements carry units.
  - **Identity**: the surveyor is the signed-in user, and a device-recorded identity
    that differs is rejected.
- **Sync** (`POST …/field/sync`): ordered operations, idempotent by operation id
  (`duplicate`).
  - Same base revision → `updated`.
  - Different sections changed since base → `merged`.
  - Same section changed → `conflict`, returning the server copy.
  - Invalid data, another surveyor's submission, or a locked (decided) submission →
    `rejected`, with nothing changed.
  - Each submission also updates the M03 `surveys` layer (point, GPS accuracy,
    observations), so maps and dashboards show it.
- **Photos**: multipart upload keyed by a client photo id (idempotent), images only,
  SHA-256, device position and accuracy at capture, EXIF GPS if present. The geotag
  source is reported (device / EXIF / none).
- **Officer decisions** (`field:decide`: Administrator, District Officer; not on their
  own submission): accept, reject or request reassessment. Accepting:
  - locks the submissions and verifies the survey;
  - feeds accepted values into `candidate_params` (soil HSG, terrain slope, well depth,
    channel slope, observed ownership as `land_status`; source "field survey …
    (accepted by officer)");
  - **re-runs M12 structure recommendation and M19 feasibility** for the site;
  - lists other stored results covering the site (MCDA, ranking, storage, screening,
    portfolio, permission checklist) as needing a re-run from their own screens. They
    are not re-run automatically, because they need inputs or heavy processing.
  - Reassessment reopens the assignment.
- **PWA** (`/field-app`): manifest, icons, service worker (network-first navigations,
  cache-first built assets, API never cached; registered in production builds only).
  - IndexedDB stores: assignments, drafts, outbox, photos, identity/device.
  - GPS capture with an accuracy warning above 15 m, and a manual-position fallback
    recorded as manual.
  - Camera capture stores the image blob with the current position.
  - The queue sends only changed sections; sync is ordered per project, then photos are
    uploaded.
  - Conflicts show "keep mine" or "use server's". Rejections show the server's reason.
- **Dashboard** (M33 Field screen): assign visits; view a site's submissions, photos and
  field parameters; record decisions and see what was recalculated.
- **Verification**:
  - Backend: `tests/test_field.py` (2).
  - Frontend: `src/field/sync.test.ts` (4 sync, merge and conflict cases).
  - In a browser: download visit → enter manual position, soil, stream and ownership →
    queue → sync. The server received revision 1 with all sections.
- **Fixed during the browser test**: rapid consecutive edits started from a stale draft
  and overwrote each other.
- **Not verified**:
  - Service-worker registration failed inside the desktop app's embedded browser
    ("unknown error fetching the script", although the server returns it as
    `text/javascript` with status 200), so offline reload of the app shell is
    **untested**.
  - Real device GPS and camera were not available.
  - Offline mode was not simulated (the pane cannot go offline). The storage and queue
    work offline by design, but only online use was exercised.
- New permissions: `field:assign`, `field:decide`. Civil Engineers can now submit
  surveys. Migration `0025_field`.

## M36: Complete system integration and deployment (2026-12-24)

- **End-to-end workflow**: `app/demo/seed.py` builds the reproducible KK-DEMO project
  (synthetic fixtures, every item labelled) through the real API in 32 steps, from
  project creation and study area to DPR export. It doubles as a smoke test (`--report`
  writes step results).
- **System test** (`tests/test_system_integration.py`) runs that workflow, then
  validates:
  - geometry validity and EPSG:4326, with candidates inside the study area and basin;
  - runoff bounds and the water-balance closure;
  - ranking order;
  - portfolio budget, eligibility and remaining budget;
  - every computed BOQ quantity re-derived from its formula;
  - the GLB parses and miniature parts are watertight;
  - DPR, letter and ZIP exports;
  - every project GET endpoint returns 401 without a token;
  - 14 write endpoints return 403 for a field surveyor, and the restricted layer is
    hidden;
  - every permission-gated agent tool refuses a surveyor.
- **Performance**: `scripts/profile_api.py` and
  [reports/performance.md](reports/performance.md). DPR exports are now cached.
- **Deployment**:
  - `docker-compose.prod.yml`: Nginx with TLS and security headers, no source mounts,
    database and Redis internal, log rotation, health checks, and a backup service with
    a check on every dump.
  - Also `frontend/Dockerfile.prod`, `frontend/nginx.conf`, `.env.production.example`,
    and `scripts/{backup_loop,restore_db,healthcheck,make_dev_cert}.sh`.
  - **Verified** on test ports: HTTPS, redirect, headers (a header-inheritance defect
    was found and fixed), secure-cookie login and refresh, 401 without a token,
    database not published, backup written. Then torn down.
- **Documentation**: `docs/INSTALLATION.md`, `docs/USER_MANUAL.md`, `docs/API.md` (plus
  `openapi.json`, generated by `scripts/export_openapi.py`), `ARCHITECTURE.md`,
  `docs/DATASETS.md`, `docs/MODEL_EVALUATION.md`, `docs/KNOWN_LIMITATIONS.md`,
  `docs/OPERATIONS.md`, `DEMO_GUIDE.md`, `MODULE_COMPLETION_MATRIX.md`.
- **Not done**: a restore drill, real TLS certificates, alerting integration, load
  testing, and a browser end-to-end test suite.
