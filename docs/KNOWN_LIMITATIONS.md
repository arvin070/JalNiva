# Known limitations

## Data and validity

- **All data is synthetic** (see [DATASETS](DATASETS.md)). No result is valid for a
  real site.
- **No model has been validated against observations** (see
  [MODEL_EVALUATION](MODEL_EVALUATION.md)): runoff, storage, ranking and hazards alike.
- **Rule sets, templates and weights are provisional**, and every output says so.
- **Tamil text is provisional**: letter templates, assistant answers and the router
  vocabulary.

## Scope by design

- **Decision support only.** JALNIVA never approves, sanctions, signs, seals or certifies
  safety. Officials do. Designs and 3D models are conceptual.
- **Ownership is as observed or loaded, not title-verified.** Unknown ownership never
  becomes "government".

## Technical

- **One backend process**: processing runs on in-process worker threads, so there is no
  horizontal scaling yet. Celery is not used; Redis is not used beyond a health check.
- **Analysis runs and authoring are mostly API-only**. The frontend shows all results
  and handles governance workflows (permissions, documents, DPR review, field decisions)
  (see [REMAINING_TASKS](../REMAINING_TASKS.md)).
- **Assistant**:
  - plans are fixed per intent (no free-form tool use);
  - retrieval is lexical;
  - no language model was evaluated.
- **PWA**: offline reload through the service worker is untested in a real browser;
  device GPS and camera were not tested on real hardware.
- **Basemap**: online OpenStreetMap tiles. Offline use needs the basemap switched off or
  a local tile server.
- **DPR**: images come from the M24 miniature preview only (no rendered photographs).
  The Gantt chart is shown as a table in exports.
- **Large DEMs**: whole-raster hydrology is refused above `MAX_HYDROLOGY_CELLS`, to
  protect 12 GB machines. District-scale data may need tiling, which is not
  implemented.
- **Browser tests**: there is no automated browser test suite.
