# Dataset status (M37 audit, 2026-12-24)

| | Count | Detail |
|---|---|---|
| **Real datasets loaded or tested** | **0** | No authorised Kanniyakumari data is in the repository or the database |
| Synthetic fixtures | 5 raster/vector datasets + rate schedule + 2 documents + test-only layers | DEM, land use, rainfall, soil, wells (`app/ingest/synthetic.py`); `DEMO-*` rates; demo documents |
| Datasets flagged `is_demo` in KK-DEMO | 5 of 5 | every result built on them carries DEMONSTRATION warnings |

What the synthetic data means for results:

- **Terrain, watersheds, drainage and candidates**: geometrically valid and placed near
  Nagercoil (system test), but the landscape is invented.
- **Runoff and storage**: numerically consistent (runoff ≤ rainfall; water balance closes
  within 0.5 m³), but not calibrated.
- **Hazards**: "high" extreme rainfall comes from the synthetic 12-year record crossing
  the provisional threshold. Flood, landslide and erosion are "unknown" because no
  hazard layers are loaded.
- **Land**: every site is "unknown", because no cadastral layer is loaded. Private land
  cannot be ruled out, and the assistant says so.
- **Costs**: demonstration rates only. Excluded from letters; labelled in DPRs and
  portfolios.
- **Administrative boundaries**: none in KK-DEMO, so village names in letters and DPRs
  show as "missing". (The DPR tests use a demonstration village boundary.)

The real datasets needed, their likely sources and how they are ingested are in
[docs/DATASETS.md](docs/DATASETS.md).
