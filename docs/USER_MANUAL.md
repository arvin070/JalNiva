# User manual

JALNIVA helps a district team find, assess, plan and document water-conservation
structures (check dams, farm ponds, percolation tanks, recharge structures). It is a
**decision-support** tool:

- it never approves a site, design, cost, permission or letter;
- it never certifies engineering safety;
- every model output is labelled as an estimate;
- demonstration data is always marked.

## Roles

| Role | Typical work |
|---|---|
| Administrator | Everything, including members, rule sets and audit |
| District Officer | Oversee all projects; verify permissions and rates; approve DPRs; authorise letters; decide on sites after field visits |
| Civil Engineer | Designs, BOQ, costs, execution plans, permission cases, letter drafts, DPR drafts, field visits |
| GIS Analyst | Datasets, layers, terrain and hydrology runs |
| Field Surveyor | Field visits in the offline app; read access to most data (not restricted land records) |

Menus show only what your role can do. The server checks every action again.

## The workflow, screen by screen

| Step | Where | Notes |
|---|---|---|
| 1. Create a project; pick the area | Projects | District, state and metric CRS |
| 2. Load datasets | GIS map & layers (dataset list); upload via API/ingest | Record source and licence; flag demonstration data |
| 3. Terrain, flow, watersheds, drainage | Watershed explorer (results); runs via API | Large DEMs are refused above the memory limit |
| 4. Runoff | Rainfall & runoff; Watershed explorer | Seasonal 75 % dependable runoff is used downstream |
| 5. Candidate sites | Suitability heatmap; GIS map | Scores are screening indicators |
| 6. Structure recommendation, environment, hazards, land | Risk & land; Compare sites | Screening flags issues; it does not clear or refuse anything |
| 7. Permissions | Permission tracker | Opened from the checklist; internal stages are separate from official decisions |
| 8. Rank sites | Suitability heatmap (MCDA table) | Provisional weights unless reviewed |
| 9. Field verification | Field app (offline) and Field verification | Officers accept, reject or request reassessment; acceptance re-runs the site's evaluations |
| 10. Conceptual design | Engineering workspace (Design tab) | Reviewed by a second engineer; conceptual only |
| 11. 3D model | 3D viewer | Conceptual visualisation, with an optional printable miniature |
| 12. BOQ and cost | Engineering workspace (BOQ, Cost) | Demonstration rates are labelled and excluded from letters |
| 13. Budget optimisation | Budget optimisation | Three portfolios, with reasons for every choice |
| 14. Execution plan | Engineering workspace (Execution schedule) | Construction cannot be marked started until permissions and sanctions are recorded |
| 15. Documents | Documents | Folders, versions, checksums, packages, ZIP export |
| 16. Letters | Assistant or API (letters) | Missing information is marked, never invented; authorisation is by an officer; nothing is signed or sent by the system |
| 17. Preliminary DPR | Reports (DPR) | Site, village or district; draft until reviewed and approved; DOCX and PDF |

## The offline field app (`/field-app`)

1. **While online and signed in**, press **Download visits**. Your assigned visits are
   stored on the device.
2. In the field, open a visit:
   - **Capture GPS**. Positions worse than ±15 m are flagged. Manual entry is possible
     and is recorded as manual.
   - Fill in measurements, soil, stream, land remarks, community feedback (groups, not
     personal names) and hazards. Engineers can add a recommendation.
   - Take photographs. Each one keeps the device position at that moment.
3. Press **Queue for sync**. Everything stays on the device until you are online.
4. Back online, press **Sync**. Results:
   - **created / updated / merged**: done.
   - **conflict**: someone changed the same section; choose *Keep mine* or *Use
     server's*.
   - **rejected**: the reason is shown (for example, an invalid value).
5. An officer then reviews the visit on the **Field verification** screen.

## The assistant

Ask in English or Tamil, for example:

- "Compare CD-0001 and PT-0002"
- "ரூ. 50 லட்சத்திற்குள் திட்டம்"

Each answer shows:

- whether it was **verified against tool output**;
- its sources;
- an execution trace.

Actions that create records (only letter drafts) need **Allow actions** and the right
role. Tamil answers are provisional wording.

## Reading the labels

| Label | Meaning |
|---|---|
| DEMONSTRATION | Synthetic data: not for decisions |
| Provisional / unreviewed | Rules or weights not yet approved by the responsible authority |
| TO VERIFY / MISSING (letters); Not available (DPR) | Information the records do not support |
| Internal stage vs Official status (permissions) | Only a verified decision order is official |
| Conceptual | Designs and 3D models are not construction drawings |
