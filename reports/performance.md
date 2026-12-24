# Performance profile (M36/M37)

Measured 2026-12-24 on the development laptop (15 GiB RAM reported by the OS, 12 CPU threads, NVIDIA RTX 3050 6 GB Laptop GPU — the GPU is **not used**: no component needs one; the memory limits below target a 12 GB budget), against the Docker dev stack with the synthetic KK-DEMO project (164 candidate sites, 120 × 120 DEM). Production hardware and real, larger datasets will differ.

## API latency (`scripts/profile_api.py`, warm server)

| Endpoint | n | p50 ms | p95 ms | max ms |
|---|---|---|---|---|
| project list | 10 | 6.5 | 7.4 | 8.8 |
| layer list | 10 | 10.2 | 16.7 | 25.3 |
| candidate layer (all) | 10 | 65.3 | 71.5 | 73.7 |
| watersheds | 10 | 13.1 | 15.1 | 15.4 |
| latest MCDA | 10 | 10.0 | 12.6 | 13.2 |
| permit dashboard | 10 | 17.4 | 26.3 | 34.4 |
| documents | 10 | 12.2 | 13.6 | 15.0 |
| cost estimates | 10 | 26.1 | 34.3 | 50.1 |
| portfolio runs | 10 | 8.7 | 10.0 | 11.0 |
| 3D model (GLB) | 10 | 36.1 | 46.1 | 1249.5 |
| DPR export (PDF) | 10 | 681.2 | 790.4 | 1008.0 |
| assistant: compare sites | 3 | 41.9 | 41.9 | 55.3 |
| assistant: budget plan | 3 | 74.1 | 74.1 | 304.7 |

DPR export was the slowest read (≈0.7–1 s, PDF shaping with Noto fonts). It is now **cached** by content checksum + review state: first export ≈0.96 s, repeats ≈8 ms.

## Full workflow (demo seed, in-process, synthetic data)

| Step | s |
|---|---|
| flow routing | 2.07 |
| calculate runoff | 1.3 |
| export DPR (PDF) | 1.07 |
| load datasets | 0.4 |
| generate candidate sites | 0.37 |
| estimate construction cost | 0.32 |
| export DPR (DOCX) | 0.17 |
| rank sites (ML/ensemble) | 0.14 |
| soil and groundwater | 0.12 |
| generate preliminary DPR | 0.12 |
| **all 31 steps** | **7.3** |

## Memory (docker stats, idle after the profile)

| Service | Used / limit |
|---|---|
| backend | 425 MiB / 1 GiB |
| db (PostGIS + pgvector) | 116 MiB / 1 GiB |
| frontend (Vite dev) | 58 MiB / 512 MiB |
| redis | 2 MiB / 256 MiB |

## Measures in place for 12 GB RAM

- Compose memory limits (dev ≈ 2.8 GB total, prod ≈ 4 GB); one processing worker thread by default; whole-raster hydrology refused above `MAX_HYDROLOGY_CELLS`.
- No model is loaded at start-up: the assistant uses no language model by default and a local hashing embedder (no model download); ML ranking models (joblib) load only when a ranking with a trained model is requested.
- Long jobs (terrain, flow, watersheds, drainage, candidates, soil/groundwater) run as background jobs with progress, cancel, retry and start-up recovery.
- Caching: content-addressed object store; DPR export cache; frontend lazy-loads the MapLibre (1.1 MB) and Three.js (0.6 MB) bundles only on their screens.
- PostGIS GiST indexes on all geometry columns; pgvector HNSW index for retrieval.

## Not profiled

- Real DEMs at district scale (expect raster steps to dominate; test with the real CartoDEM tile before the demo).
- Concurrent users; the production backend runs one process by design (in-process job workers).
