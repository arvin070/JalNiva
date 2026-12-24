# Model evaluation report

**Summary.** No model in JALNIVA has been validated against real observations. No real
outcome, gauge, survey or approval data was available, so every accuracy figure is
either a numerical-consistency check or a test on synthetic data. This report states
what was checked and what was not.

## Deterministic calculations

| Model | Method | Checked | Not checked |
|---|---|---|---|
| Terrain (M05) | slope, aspect, curvature, TPI on the DEM | unit tests on analytic surfaces | real DEM error propagation |
| Flow and watersheds (M06–M08) | D8 flow routing (PySheds), outlet-based delineation | tests on the synthetic valley: one basin, nested sub-watersheds, drainage order | real stream networks, flat or depression handling at scale |
| Runoff (M09) | SCS-CN with AMC, event and seasonal (each rainy day an event) | runoff never exceeds rainfall in any year; dependable (75 %) ≤ median ≤ heavy (system test) | calibration against gauged flow; the CN table is a provisional default |
| Storage and recharge (M21) | elevation–area–volume from the DEM; daily bucket water balance | **mass balance closes** (\|inflow − spill − evaporation − recharge − end storage\| ≤ 0.5 m³ in every scenario); captured ≤ inflow (system test) | DEM vertical error effects beyond the stated ±; percolation rate is user-supplied |
| Hydraulic scenarios (M22) | shared upstream runoff by network | tests on synthetic networks; shared runoff not double counted | real cascading behaviour |
| Design quantities (M20) and BOQ (M25) | template formulas | **every computed BOQ quantity re-derived from its formula and inputs** (system test); unit tests per template | engineering adequacy (not claimed; designs are conceptual) |
| Cost (M26) | quantity × rate with adjustments, low/expected/high, lifecycle present value | unit tests; double-counting warnings | real rates: only demonstration rates were used |
| Portfolio (M27) | MILP (OR-Tools SCIP), lexicographic objectives | **every portfolio ≤ budget, only eligible alternatives selected, remaining budget consistent** (system test); infeasibility diagnosis tests | sensitivity to benefit uncertainty |
| Execution (M28) | resource-constrained CPM with calendars | float and critical-path consistency tests | real productivity rates |

## Ranking (M13 MCDA and M14 ML)

- **MCDA (M13)**: TOPSIS with provisional default weights (or AHP-derived ones). The
  weight sensitivity analysis (±% per criterion) reports the maximum rank shift for each
  site. System test: scores are within 0–100, and rank order agrees with score order.
  **The default weights have not been agreed with stakeholders**; every MCDA result
  says so.
- **ML ranking (M14)**: Random Forest or XGBoost trained on **officer-recorded site
  outcomes**, with spatial block cross-validation (accuracy, F1, Brier, ROC-AUC). It
  refuses to train below a minimum number of labels per class. Without a trained model
  the ranking falls back to the MCDA baseline and says so.
  - **Status**: no real outcomes exist, so no model has been trained on real data and
    no predictive skill can be claimed.
  - The training code is tested on synthetic labels only, which shows the pipeline
    runs, not that it predicts well.
  - The KK-DEMO ranking is the MCDA baseline ("M13 MCDA baseline").

## Assistant (M34)

| Component | Evaluation | Result |
|---|---|---|
| Rule-based router (English and Tamil) | 11 parametrised questions, including the 6 specified examples in English and 3 in Tamil | 11/11 routed correctly, with correct amounts and structure types. This set is tiny and written by the developer: **not** a measure of real-world accuracy. |
| Verification agent | injected hallucinations (invented number, unknown site code, undisclosed demonstration data) | all detected; the LLM answer is discarded and the deterministic answer kept |
| Retrieval (hashing embedder) | access-filter test; lexical relevance on synthetic documents | restricted text never returned to field roles. Lexical only: synonyms and paraphrases are missed. |
| Language model (optional) | **none run** | English and Tamil rephrasing quality unmeasured; disabled by default |

## What a real evaluation needs

1. Gauged streamflow (or tank-level records) to calibrate CN and evaluate seasonal
   runoff.
2. Surveyed tank or check-dam capacities to compare with M21 storage estimates.
3. Officer-recorded outcomes for at least the minimum labelled sites per class, across
   several spatial blocks, to train and cross-validate M14. Report the metrics on a
   held-out block.
4. A set of real user questions in English and Tamil, labelled by officers, to measure
   routing accuracy. Also a reviewed Tamil vocabulary.
