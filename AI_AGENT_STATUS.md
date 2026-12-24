# AI agent status (M37 audit, 2026-12-24)

**Summary.** **12 of 12 agents are functional.** All of them run as **deterministic tool
agents**: they call existing module services and never compute engineering, hydrology or
cost figures themselves. The Orchestrator is a LangGraph state graph. **No language model
was run** at any point in development or testing. The optional LLM path (Ollama or
OpenAI-compatible) is implemented and its safety behaviour is tested with injected
answers; its answer quality is unmeasured.

## Agents

| # | Agent | Kind | Tools (permission) | Evidence |
|---|---|---|---|---|
| 1 | Orchestrator | LangGraph `StateGraph`: understand → plan → authorise → execute → compose → verify | routes to the 11 agents below | `tests/test_assistant.py` (16); all six specified example questions answered and verified on KK-DEMO |
| 2 | Geospatial | deterministic | layer_summary, site_location, sites_in_village (read) | assistant tests; demo questions |
| 3 | Hydrology | deterministic | runoff_summary, site_storage (read) | demo "runoff and storage at CD-0001" |
| 4 | Site Selection | deterministic | top_candidates, explain_candidate, field_checks, compare_candidates (read) | `tests/test_ml_ranking.py`; assistant compare |
| 5 | Environmental Risk | deterministic | summarize_candidate, required_reviews, highest_risk (read) | `tests/test_environment.py` |
| 6 | Land and Legal | deterministic | permission_checklist, missing_documents, next_steps, land_summary, sites_by_land_status, permission_status (read) | `tests/test_compliance.py`; demo "private land" |
| 7 | Engineering Design | deterministic | template_fields, completeness_report, derived_quantities, compare_alternatives, review_status (read) | `tests/test_design.py` |
| 8 | 3D Modelling | deterministic | model_for_site (read) | demo "Show the proposed 3D model" |
| 9 | Cost Optimization | deterministic (MILP via M27 service) | compare_portfolios, explain_alternative, shared_runoff, budget_what_if (read; what-if is not saved) | `tests/test_portfolio.py`; demo budget question (EN and TA) |
| 10 | Execution Planning | deterministic | critical_path, task_readiness, procurement_schedule, resource_peaks, maintenance_calendar (read) | `tests/test_execution.py` |
| 11 | Documentation | deterministic, plus RAG | letter_missing_information, suggest_annexures, search_documents, package_status, letter_status (read); **draft_letter (`letter:draft`, writes a DRAFT only)** | `tests/test_letters.py`, `tests/test_assistant.py` |
| 12 | Verification | deterministic checker | verify_answer (read) | detects invented numbers and site codes, invalid citations, undisclosed demonstration data |

## Capabilities checked

| Capability | Status | Evidence |
|---|---|---|
| Tool calling with typed JSON-schema arguments | Works | missing or unexpected arguments are refused |
| Agent communication | Works | through the orchestrator's shared state; results feed compose and verify (agents do not call each other directly) |
| Tool permissions | Works | every tool declares a permission. The system test checks that each permission-gated tool refuses a field surveyor. |
| Write protection | Works | only `draft_letter` writes, and only with `allow_actions` and `letter:draft` (tested both ways) |
| Fabrication prevention | Works | numbers and site codes must trace to tool output; a model answer that fails is discarded (tested) |
| Citations | Works | every answer lists result, record or document ids |
| Execution traces | Works | per-node and per-tool timing and outcome, stored with each message |
| Conversation history | Works | per user, private (tested 404 for another user) |
| English and Tamil | Works | the router handles both, including inflected Tamil amounts. **Tamil wording is provisional.** |
| RAG (pgvector) | Works | HNSW cosine index; access-level filtering before ranking (tested). The embedder is lexical, not semantic. |
| LLM provider (Ollama / OpenAI-compatible) | **Implemented, not run** | disabled by default; failures fall back silently to the deterministic answer |

## What is not done

- No LLM-planned (free-form) tool use: plans are fixed per intent. This is deliberate,
  for auditability.
- The routing test set is tiny and written by the developer (17 questions). It needs
  real officer questions in both languages.
- Only one write tool. The assistant cannot run analyses (for example "re-run MCDA");
  users run them from the modules.
