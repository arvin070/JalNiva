# Hackathon demonstration guide

A 10–12 minute walk-through on the **KK-DEMO** project. **Say at the start that every
map, number, record and approval in the demo is a synthetic fixture.** The terrain is
generated and only placed near Nagercoil; rates are demonstration rates; Tamil wording is
provisional.

## Before the demo (about 10 minutes)

```bash
sudo systemctl start docker              # if the Docker daemon is not running
docker compose up -d                      # db (PostGIS + pgvector), redis, backend, frontend
docker compose exec -e JALNIVA_DEMO_PASSWORD='<your 12+ char password>' backend \
  python -m app.demo.seed --reset         # expect "32/32 steps succeeded" (~10 s)
```

- Open <http://localhost:5173> (or the `FRONTEND_HOST_PORT` you set) and sign in as
  `demo.admin@jalniva-demo.example.com` with that password.
- Open a second browser profile as `demo.surveyor@…` for the field app, and one as
  `demo.officer@…` for decisions.
- Optional: check the internet basemap loads. Without internet, untick "Basemap
  (online)"; project layers still display.

## Script

| # | Screen | Show | Say |
|---|---|---|---|
| 1 | District overview | live counts (164 candidates, 6 watersheds…), analyses on record, demonstration-rate warning | "Nothing on this page is hardcoded; it reads the project's records." |
| 2 | GIS map & layers | toggle layers, search `CD-0001`, click a site | Layers come from PostGIS; point size is the screening score. |
| 3 | Watershed explorer | click S-002 → downstream; runoff results | SCS-CN runoff; the 75 % dependable value feeds storage. |
| 4 | Suitability heatmap | filter "check dam", raise minimum score; MCDA table and its provisional-weights warning | Ranking is screening, not approval. |
| 5 | Compare sites | pick PT-0001 and CD-0001 | Missing analyses are shown as missing; nothing is invented. |
| 6 | Risk & land | "unknown" land (no parcel layer); hazard status from synthetic rainfall | Screening flags issues; it never grants clearance. |
| 7 | Field app (surveyor) | Download visits → open → manual position → soil / stream → Queue → Sync | Works offline (IndexedDB); conflicts are detected by section. |
| 8 | Field verification (officer) | site CD-0001: submissions, accepted decision, re-run M12/M19 | Officer decisions feed accepted field values into the evaluations. |
| 9 | Engineering workspace | design inputs with sources, drawing, BOQ (formula per item), cost charts with DEMONSTRATION label, Gantt | Conceptual only; a second engineer reviews. |
| 10 | 3D viewer | CD-0001 model, vertical exaggeration, printable miniature | Conceptual visualisation. |
| 11 | Budget optimisation | three portfolios, budget-used bar, reasons | OR-Tools MILP; shared runoff is not double counted. |
| 12 | Permission tracker | dashboard bottlenecks; a case's internal stage vs official status; history "hash chain verified" | Official only with a verified decision order. |
| 13 | Documents | folders, checksum re-check, officer package with missing attachments | Every version is checksummed. |
| 14 | Reports (DPR) | open the site DPR, its gaps; export PDF | "PRELIMINARY DRAFT" until a different officer approves. |
| 15 | Assistant | "Compare these three sites", then the Tamil budget example; open Sources and Execution trace | 12 agents; every answer is verified against tool output; no language model is needed. |

## If something goes wrong

| Problem | Fix |
|---|---|
| Seed fails | It prints which step failed. `docker compose logs backend --tail=100`, then rerun with `--reset`. |
| "Invalid email or password" | Use the same password you gave the seed. After 5 failures the account locks for 15 minutes; rerun the seed to reset it. |
| Blank map | Internet basemap blocked: untick "Basemap (online)". |
| Slow first DPR export | About 1 s; it is cached after that. |

## Honest answers to likely questions

- **Real data?** None yet. See [docs/DATASETS.md](docs/DATASETS.md) for what is needed
  and where it comes from.
- **Accuracy?** Not validated against real observations. See
  [docs/MODEL_EVALUATION.md](docs/MODEL_EVALUATION.md).
- **Is it AI?** Twelve agents built on deterministic tools, with a LangGraph
  orchestrator. A language model is optional, was not run, and cannot add facts.
- **Can it approve things?** No. Approvals, sanctions, signatures and safety
  certification stay with officers and engineers.
