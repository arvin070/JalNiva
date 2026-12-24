"""M34 Orchestrator Agent: a LangGraph graph over the specialist agents.

    understand → plan → authorise → execute → compose → verify

- understand: language, entities and intent by rules; a configured LLM is consulted only
  when the rules are unsure, and only an intent from the fixed list is accepted.
- plan: a fixed, auditable mapping from intent to typed agent tools (no free-form tool use).
- authorise: each tool's permission is checked against the asker's project role; tools that
  change records run only when the request explicitly allows actions.
- execute: tools call the existing module services; nothing is recalculated here.
- compose: a deterministic answer (English or Tamil) from tool outputs; an LLM, if
  configured, may rephrase it.
- verify: the Verification Agent checks numbers, site codes, citations and demonstration
  disclosure; an LLM answer that fails is discarded for the deterministic one.
"""

import time
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph
from sqlalchemy import select

from app.agents import (
    cost_optimization,
    documentation,
    engineering_design,
    environmental_risk,
    execution_planning,
    geospatial,
    hydrology,
    land_legal,
    modelling_3d,
    site_selection,
    verification,
)
from app.agents.base import Agent, AgentContext
from app.assistant import nlu, rag
from app.assistant.llm import LLM
from app.core.exceptions import AppError
from app.core.permissions import has_permission
from app.models.design import DesignRecord
from app.models.execution import ExecutionPlan

AGENTS: dict[str, Agent] = {a.name: a for a in (
    geospatial.agent, hydrology.agent, site_selection.agent, environmental_risk.agent,
    land_legal.agent, engineering_design.agent, modelling_3d.agent, cost_optimization.agent,
    execution_planning.agent, documentation.agent, verification.agent)}
ORCHESTRATOR = {
    "agent": "orchestrator", "kind": "LangGraph state graph",
    "purpose": "Route a question to specialist agents, run their tools under the asker's "
               "permissions, compose and verify the answer.",
    "nodes": ["understand", "plan", "authorise", "execute", "compose", "verify"],
    "guardrails": ["Only tools from a fixed plan per intent are run.",
                   "Engineering, hydrology and cost figures come from module services only.",
                   "Actions that change records need permission and an explicit request."]}


class State(TypedDict, total=False):
    query: str
    language: str
    intent: str
    intent_source: str
    entities: dict[str, Any]
    plan: list[dict[str, Any]]
    results: list[dict[str, Any]]
    answer: str
    warnings: list[str]
    citations: list[dict[str, Any]]
    verification: dict[str, Any]
    llm: dict[str, Any]
    trace: list[dict[str, Any]]
    retrieval: list[dict[str, Any]]


class Runner:
    """Holds request context for the graph nodes (DB session, role, settings)."""

    def __init__(self, ctx: AgentContext, allow_actions: bool):
        self.ctx, self.allow_actions = ctx, allow_actions
        self.llm = LLM(ctx.settings)

    def _t(self, state: State, node: str, t0: float, **kw) -> list[dict]:
        return [*state.get("trace", []), {"node": node, "ms": round((time.perf_counter() - t0)
                                                                    * 1000, 1), **kw}]

    # ------------------------------------------------------------------ understand
    def understand(self, state: State) -> State:
        t0 = time.perf_counter()
        p = nlu.parse(state["query"])
        intent, source = p.intent, "rules"
        if p.confidence < 0.45 and self.llm.enabled:
            alt = self.llm.classify(state["query"], nlu.INTENTS)
            if alt:
                intent, source = alt, "llm"
        ents = dict(p.entities)
        q = state["query"].lower()
        for v in geospatial.village_names(self.ctx):
            if v.lower() in q:
                ents["village"] = v
        return {"language": p.language, "intent": intent, "intent_source": source,
                "entities": ents,
                "trace": self._t(state, "understand", t0, intent=intent, source=source,
                                 confidence=p.confidence, entities=ents)}

    # ------------------------------------------------------------------ plan
    def _ids(self, codes: list[str]) -> list[str]:
        out = []
        for c in codes:
            try:
                out.append(str(geospatial.site_by_code(self.ctx, c).id))
            except AppError:
                pass
        return out

    def _top_codes(self, n: int) -> list[str]:
        try:
            r = site_selection.top_candidates(self.ctx, limit=n)
            return [x["candidate_code"] for x in r["answer"]]
        except AppError:
            return []

    def _design(self, code: str | None) -> DesignRecord | None:
        q = select(DesignRecord).where(DesignRecord.project_id == self.ctx.project_id)
        if code:
            ids = self._ids([code])
            if not ids:
                return None
            q = q.where(DesignRecord.candidate_site_id == ids[0])
        return self.ctx.db.scalar(q.order_by((DesignRecord.status == "concept_reviewed").desc(),
                                             DesignRecord.created_at.desc()).limit(1))

    def plan(self, state: State) -> State:
        t0 = time.perf_counter()
        i, e = state["intent"], state["entities"]
        codes = e.get("site_codes", [])
        st = e.get("structure_type")
        steps: list[dict[str, Any]] = []
        notes: list[str] = []

        def add(agent, tool, **args):
            steps.append({"agent": agent, "tool": tool, "args": args})

        if i == "find_sites":
            if e.get("village"):
                add("geospatial", "sites_in_village", village=e["village"],
                    **({"structure_type": st} if st else {}))
            elif e.get("village_reference"):
                notes.append("no_village_named")
            add("site_selection", "top_candidates", limit=10, **({"structure_type": st}
                                                                   if st else {}))
        elif i == "budget_plan":
            if e.get("amount_inr"):
                add("cost_optimization", "compare_portfolios")
                add("cost_optimization", "budget_what_if", budget=e["amount_inr"])
            else:
                notes.append("no_amount")
        elif i == "private_land":
            add("land_legal", "sites_by_land_status")
        elif i == "draft_letter":
            site = codes[0] if codes else None
            if site is None:
                d = self._design(None)
                if d is not None and d.candidate_site_id:
                    from app.models.geo import CandidateSite
                    c = self.ctx.db.get(CandidateSite, d.candidate_site_id)
                    site = c.candidate_code if c else None
                    notes.append("letter_site_from_design")
            add("documentation", "draft_letter",
                letter_type=e.get("letter_type") or "administrative_approval_request",
                language=state["language"], **({"candidate_code": site} if site else {}))
        elif i == "compare_sites":
            use = codes if len(codes) >= 2 else self._top_codes(3)
            if len(codes) < 2:
                notes.append("compare_top_ranked")
            ids = self._ids(use)
            if len(ids) >= 2:
                add("site_selection", "compare_candidates", candidate_ids=ids)
                for c in use[:4]:
                    add("hydrology", "site_storage", candidate_code=c)
            else:
                notes.append("compare_no_sites")
        elif i == "show_3d":
            add("modelling_3d", "model_for_site", **({"candidate_code": codes[0]} if codes else {}))
        elif i == "hydrology":
            add("hydrology", "runoff_summary")
            for c in codes[:3]:
                add("hydrology", "site_storage", candidate_code=c)
        elif i == "geospatial":
            add("geospatial", "layer_summary")
            for c in codes[:3]:
                add("geospatial", "site_location", candidate_code=c)
        elif i == "environment":
            if codes:
                for cid in self._ids(codes[:3]):
                    add("environmental_risk", "summarize_candidate", candidate_id=cid)
            else:
                add("environmental_risk", "highest_risk", limit=5)
        elif i == "permissions":
            add("land_legal", "permission_status")
        elif i == "schedule":
            plan = self.ctx.db.scalar(select(ExecutionPlan).where(
                ExecutionPlan.project_id == self.ctx.project_id)
                .order_by(ExecutionPlan.updated_at.desc()).limit(1))
            if plan:
                add("execution_planning", "critical_path", plan_id=str(plan.id))
                add("execution_planning", "maintenance_calendar", plan_id=str(plan.id), years=5)
            else:
                notes.append("no_plan")
        elif i == "design":
            d = self._design(codes[0] if codes else None)
            if d:
                add("engineering_design", "derived_quantities", design_id=str(d.id))
                add("engineering_design", "review_status", design_id=str(d.id))
            else:
                notes.append("no_design")
        elif i == "documents":
            notes.append("retrieval")
        return {"plan": steps, "entities": {**e, "_notes": notes},
                "trace": self._t(state, "plan", t0, steps=[f"{s['agent']}.{s['tool']}"
                                                           for s in steps], notes=notes)}

    # ------------------------------------------------------------------ authorise
    def authorise(self, state: State) -> State:
        t0 = time.perf_counter()
        out = []
        for s in state["plan"]:
            t = AGENTS[s["agent"]].tools[s["tool"]]
            if not has_permission(self.ctx.role, t.permission):
                s = {**s, "denied": f"your role lacks {t.permission.value}"}
            elif t.writes and not self.allow_actions:
                s = {**s, "denied": "this changes records; ask again with actions allowed"}
            out.append(s)
        return {"plan": out, "trace": self._t(
            state, "authorise", t0, denied=[f"{s['agent']}.{s['tool']}: {s['denied']}"
                                            for s in out if s.get("denied")])}

    # ------------------------------------------------------------------ execute
    def execute(self, state: State) -> State:
        results, trace = [], list(state.get("trace", []))
        for s in state["plan"]:
            t0 = time.perf_counter()
            if s.get("denied"):
                results.append({**s, "ok": False, "error": s["denied"], "denied": True})
                continue
            try:
                with self.ctx.db.begin_nested():
                    out = AGENTS[s["agent"]].call(self.ctx, s["tool"], s["args"])
                results.append({**s, "ok": True, "output": out})
            except AppError as exc:
                results.append({**s, "ok": False, "error": exc.message})
            trace.append({"node": "execute", "agent": s["agent"], "tool": s["tool"],
                          "ok": results[-1]["ok"], "error": results[-1].get("error"),
                          "ms": round((time.perf_counter() - t0) * 1000, 1)})
        retrieval = []
        if "retrieval" in state["entities"].get("_notes", []):
            t0 = time.perf_counter()
            stats = rag.index_project(self.ctx.db, self.ctx.project_id,
                                      self.ctx.settings.rag_chunk_chars)
            retrieval = rag.search(self.ctx.db, self.ctx.project_id, self.ctx.role,
                                   state["query"], self.ctx.settings.rag_top_k)
            trace.append({"node": "retrieve", "index": stats, "hits": len(retrieval),
                          "ms": round((time.perf_counter() - t0) * 1000, 1)})
        return {"results": results, "retrieval": retrieval, "trace": trace}

    # ------------------------------------------------------------------ compose
    def compose(self, state: State) -> State:
        from app.assistant.compose import compose
        t0 = time.perf_counter()
        text, warnings = compose(state)
        cites = []
        for r in state["results"]:
            if r.get("ok"):
                cites += [{**c, "via": f"{r['agent']}.{r['tool']}"}
                          for c in r["output"].get("citations", [])]
        cites += [{"document_id": h["document_id"], "version": h["version"],
                   "chunk": h["chunk"], "via": "retrieval"} for h in state.get("retrieval", [])]
        llm = {"used": False, "accepted": False}
        final = text
        if self.llm.enabled and state["intent"] != "help":
            alt = self.llm.rephrase(state["query"], state["language"], facts(state), text)
            if alt:
                v = verification.verify(alt, facts(state), cites, warnings)
                llm = {"used": True, "accepted": v["passed"],
                       "rejected_because": [c["check"] for c in v["checks"] if not c["passed"]]}
                if v["passed"]:
                    final = alt
        return {"answer": final, "warnings": warnings, "citations": cites, "llm": llm,
                "trace": self._t(state, "compose", t0, llm=llm)}

    # ------------------------------------------------------------------ verify
    def verify(self, state: State) -> State:
        t0 = time.perf_counter()
        v = verification.verify(state["answer"], facts(state), state["citations"],
                                state["warnings"], self.ctx.db, self.ctx.project_id)
        return {"verification": v, "trace": self._t(state, "verify", t0, passed=v["passed"])}


def facts(state: State) -> dict[str, Any]:
    return {"results": [{"tool": f"{r['agent']}.{r['tool']}", "answer": r["output"].get("answer")}
                        for r in state.get("results", []) if r.get("ok")],
            "retrieval": [{k: h[k] for k in ("title", "text", "similarity")}
                          for h in state.get("retrieval", [])],
            "entities": {k: v for k, v in state.get("entities", {}).items()
                         if not k.startswith("_")}}


def build(runner: Runner):
    g = StateGraph(State)
    for name in ("understand", "plan", "authorise", "execute", "compose", "verify"):
        g.add_node(name, getattr(runner, name))
    g.add_edge(START, "understand")
    g.add_edge("understand", "plan")
    g.add_edge("plan", "authorise")
    g.add_edge("authorise", "execute")
    g.add_edge("execute", "compose")
    g.add_edge("compose", "verify")
    g.add_edge("verify", END)
    return g.compile()


def ask(ctx: AgentContext, query: str, allow_actions: bool = False) -> State:
    runner = Runner(ctx, allow_actions)
    return build(runner).invoke({"query": query, "trace": []})
