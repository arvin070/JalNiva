"""M18 permission and compliance engine.

The registry is a versioned rule set (kind "permission_registry"). This engine only
evaluates which registered rules may apply to a site, from facts produced by earlier
modules or supplied by the project; it never creates requirements, contacts or approval
statuses. A requirement counts as obtained ONLY when an authorised officer records a
verification with an evidence reference.

Applicability is three-valued: applicable, not_applicable, or undetermined (a fact the
rule needs is missing) — missing facts never make a rule "not applicable".
"""

from typing import Any

from sqlalchemy.orm import Session

from app.models.geo import CandidateSite
from app.services.site_params import candidate_params, latest_result

DEPARTMENTS = ("panchayat", "revenue", "water_resources", "rural_development", "forest",
               "environment", "other")
OPS = ("==", "!=", "in", "contains", "exists")
RULE_FIELDS = ("id", "status", "title", "department", "officer_designation", "jurisdiction",
               "applicability", "required_documents", "official_source", "effective_from",
               "depends_on")
IMPOUNDING = {"check_dam", "percolation_tank"}
NOTICE = ("Potential requirements from the registry, for planning. They are not legal advice "
          "and not approvals; confirm each with the named department. Unverified template "
          "rules have not been confirmed by an authorised officer.")


def validate_registry(content: dict) -> list[str]:
    errs = [f"missing '{k}'" for k in ("kind", "version", "rules", "facts", "effective_from")
            if k not in content]
    if errs:
        return errs
    ids = [r.get("id") for r in content["rules"]]
    if len(ids) != len(set(ids)):
        errs.append("rule ids must be unique")
    for r in content["rules"]:
        rid = r.get("id", "?")
        for f in RULE_FIELDS:
            if f not in r:
                errs.append(f"{rid}: missing '{f}'")
        if r.get("department") not in DEPARTMENTS:
            errs.append(f"{rid}: department must be one of {DEPARTMENTS}")
        if r.get("status") not in ("verified", "unverified_template"):
            errs.append(f"{rid}: status must be verified or unverified_template")
        src = r.get("official_source") or {}
        if r.get("status") == "verified" and not src.get("instrument"):
            errs.append(f"{rid}: a verified rule must name its official source instrument")
        if not r.get("required_documents"):
            errs.append(f"{rid}: required_documents must not be empty")
        app = r.get("applicability") or {}
        conds = app.get("any") or app.get("all")
        if not conds:
            errs.append(f"{rid}: applicability needs 'any' or 'all' conditions")
        for c in conds or []:
            if c.get("fact") not in content["facts"]:
                errs.append(f"{rid}: unknown fact '{c.get('fact')}'")
            if c.get("op") not in OPS:
                errs.append(f"{rid}: operator must be one of {OPS}")
        for d in r.get("depends_on", []):
            if d not in ids:
                errs.append(f"{rid}: depends on unknown rule '{d}'")
    if not errs and _cycle(content["rules"]):
        errs.append("depends_on contains a cycle")
    return errs


def _cycle(rules: list[dict]) -> bool:
    graph = {r["id"]: r.get("depends_on", []) for r in rules}
    state: dict[str, int] = {}

    def visit(n):
        if state.get(n) == 1:
            return True
        if state.get(n) == 2:
            return False
        state[n] = 1
        if any(visit(m) for m in graph.get(n, [])):
            return True
        state[n] = 2
        return False

    return any(visit(n) for n in graph)


def site_facts(db: Session, c: CandidateSite, project_facts: dict[str, Any]
               ) -> tuple[dict[str, Any], dict[str, str]]:
    """Facts for one candidate with their provenance."""
    params, psrc = candidate_params(db, c)
    facts: dict[str, Any] = {"structure_type": c.structure_type,
                             "impounding": c.structure_type in IMPOUNDING}
    src = {"structure_type": "candidate", "impounding": "structure type"}
    if "on_stream" in params:
        facts["on_stream"], src["on_stream"] = params["on_stream"], psrc["on_stream"]
    land = latest_result(db, c.project_id, "land_analysis", c.id)
    if land:
        facts["land_categories"] = sorted({p["ownership_category"] for p in land["parcels"]})
        facts["land_status"] = land["land_status"]
        src["land_categories"] = src["land_status"] = f"M17 result {land['_result_id']}"
    env = latest_result(db, c.project_id, "environmental_screening", c.id)
    if env:
        facts["env_overlaps"] = sorted({i["category"] for i in env["intersections"]})
        src["env_overlaps"] = f"M16 result {env['_result_id']}"
        missing = env.get("not_screened_categories") or []
        if missing:
            src["env_overlaps"] += f" (layers missing: {', '.join(missing)})"
    for k, v in project_facts.items():
        if k != "_source":
            facts[k] = v
            src[k] = f"project input: {project_facts.get('_source', 'unstated')}"
    return facts, src


def _test(c: dict, facts: dict) -> bool | None:
    if c["fact"] not in facts:
        return None
    v = facts[c["fact"]]
    op, ref = c["op"], c.get("value")
    if op == "exists":
        return v is not None
    if op == "==":
        return v == ref
    if op == "!=":
        return v != ref
    if op == "in":
        return v in ref
    return ref in (v or [])  # contains


def applicability(rule: dict, facts: dict) -> tuple[str, list[str], list[str]]:
    app = rule["applicability"]
    conds = app.get("any") or app.get("all")
    results = [(c, _test(c, facts)) for c in conds]
    met = [f"{c['fact']} {c['op']} {c.get('value')}" for c, r in results if r]
    missing = sorted({c["fact"] for c, r in results if r is None})
    if "any" in app:
        if met:
            return "applicable", met, []
        return ("undetermined", met, missing) if missing else ("not_applicable", met, [])
    if any(r is False for _, r in results):
        return "not_applicable", met, []
    return ("undetermined", met, missing) if missing else ("applicable", met, [])


def order(rules: list[dict], include: set[str]) -> list[str]:
    """Topological order of the included rules (prerequisites first)."""
    graph = {r["id"]: [d for d in r.get("depends_on", []) if d in include]
             for r in rules if r["id"] in include}
    done, out = set(), []

    def visit(n):
        if n in done:
            return
        for m in graph.get(n, []):
            visit(m)
        done.add(n)
        out.append(n)

    for n in sorted(graph):
        visit(n)
    return out


def checklist(registry: dict, facts: dict, fact_src: dict, documents: list[dict],
              verifications: list[dict]) -> dict[str, Any]:
    """documents/verifications are the records already registered for this scope."""
    items, ids = {}, set()
    for r in registry["rules"]:
        state, met, missing = applicability(r, facts)
        if state == "not_applicable":
            continue
        ids.add(r["id"])
        docs = []
        for d in r["required_documents"]:
            reg = [x for x in documents if x["rule_id"] == r["id"] and x["document_id"] == d["id"]]
            docs.append({**d, "status": "registered" if reg else "missing",
                         "records": reg})
        ver = sorted([v for v in verifications if v["rule_id"] == r["id"]],
                     key=lambda v: v["verified_at"])
        latest = ver[-1] if ver else None
        items[r["id"]] = {
            "rule_id": r["id"], "title": r["title"], "rule_status": r["status"],
            "applicability": state, "conditions_met": met, "facts_missing": missing,
            "department": r["department"], "officer_designation": r["officer_designation"],
            "jurisdiction": r["jurisdiction"], "official_source": r["official_source"],
            "effective_from": r["effective_from"], "depends_on": r.get("depends_on", []),
            "documents": docs,
            "verification": latest or {"status": "not_verified",
                                       "note": "No officer verification recorded"},
            "notes": r.get("notes"),
        }
    seq = order(registry["rules"], ids)
    for i, rid in enumerate(seq, start=1):
        it = items[rid]
        it["sequence"] = i
        blocked = [d for d in it["depends_on"] if d in items and items[d]["verification"].get(
            "status") not in ("verified_obtained", "verified_not_required")]
        it["waiting_on"] = blocked
    missing_docs = [{"rule_id": rid, "document_id": d["id"], "name": d["name"],
                     "department": items[rid]["department"]}
                    for rid in seq for d in items[rid]["documents"] if d["status"] == "missing"]
    return {"items": [items[r] for r in seq], "dependency_order": seq,
            "missing_documents": missing_docs, "facts": facts, "fact_sources": fact_src,
            "undetermined": [r for r in seq if items[r]["applicability"] == "undetermined"],
            "unverified_rules": [r for r in seq if items[r]["rule_status"] != "verified"],
            "notice": NOTICE}
