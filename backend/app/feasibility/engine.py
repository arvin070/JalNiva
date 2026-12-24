"""M19 integrated feasibility decision engine.

Decision order (a later step can never undo an earlier one, and the suitability score is
consulted only in the last step, so a high score cannot override hazards or restrictions):

1. excluded_by_verified_constraint  a hard constraint holds AND its evidence is verified
   (an authorised record, a non-demonstration authorised layer, an officer decision, or
   engineer-supplied site parameters);
2. insufficient_data                 required evidence modules have not been run;
3. further_investigation_required    an unresolved critical hazard (high or unknown), or a
   hard constraint whose evidence is not verified;
4. conditionally_suitable            moderate issues, missing recommended evidence,
   undetermined or unverified permissions, or a score below the threshold;
5. recommended_for_field_verification   none of the above.

"Recommended" means "worth a field visit", never approval.
"""

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.geo import CandidateSite, DatasetVersion
from app.models.hydro import AnalysisResult
from app.services.site_params import latest_result

STATUSES = ("recommended_for_field_verification", "conditionally_suitable",
            "further_investigation_required", "excluded_by_verified_constraint",
            "insufficient_data")
LABELS = {"recommended_for_field_verification": "Recommended for field verification",
          "conditionally_suitable": "Conditionally suitable",
          "further_investigation_required": "Further investigation required",
          "excluded_by_verified_constraint": "Excluded by verified constraint",
          "insufficient_data": "Insufficient data"}
NOTICE = ("Planning decision support. No status approves a site, a design, a permission or "
          "a land use; 'recommended' means the site merits field verification.")
TESTS = ("land_status_disputed", "env_blocking", "permission_rejected", "m12_not_suitable")


def validate_rules(content: dict) -> list[str]:
    errs = [f"missing '{k}'" for k in ("kind", "version", "required_evidence",
                                       "critical_hazards", "hard_constraints",
                                       "recommend_min_score") if k not in content]
    for hc in content.get("hard_constraints", []):
        if hc.get("test") not in TESTS:
            errs.append(f"{hc.get('id')}: test must be one of {TESTS}")
    if not 0 <= content.get("recommend_min_score", -1) <= 100:
        errs.append("recommend_min_score must be 0–100")
    return errs


def _score(db: Session, c: CandidateSite) -> tuple[float | None, str | None]:
    for kind in ("site_ranking", "mcda"):
        for r in db.scalars(select(AnalysisResult).where(
                AnalysisResult.project_id == c.project_id, AnalysisResult.kind == kind)
                .order_by(AnalysisResult.created_at.desc()).limit(10)):
            for row in r.result.get("ranking", []):
                if row["candidate_id"] == str(c.id) and row.get("score") is not None:
                    return float(row["score"]), f"{kind} {r.id}"
    return None, None


def _layer_verified(db, version_ids: list[str | None]) -> bool:
    """Evidence from authorised, non-demonstration datasets only."""
    ids = [v for v in version_ids if v]
    if not ids:
        return False
    for vid in ids:
        v = db.get(DatasetVersion, vid)
        if v is None or v.dataset.is_demo:
            return False
    return True


def evaluate(db: Session, c: CandidateSite, rules: dict) -> dict[str, Any]:
    ev = {k: latest_result(db, c.project_id, k, c.id) for k in (
        "structure_recommendation", "hazard_screening", "environmental_screening",
        "land_analysis", "permission_checklist")}
    score, score_src = _score(db, c)
    refs = {k: v["_result_id"] for k, v in ev.items() if v}
    if score_src:
        refs["score"] = score_src
    lines, issues = [], []
    hits_verified, hits_unverified = [], []

    rec, hz, env, land, perm = (ev["structure_recommendation"], ev["hazard_screening"],
                                ev["environmental_screening"], ev["land_analysis"],
                                ev["permission_checklist"])
    m12 = None
    if rec:
        m12 = next((a for a in rec["alternatives"] if a["structure"] == c.structure_type), None)

    for hc in rules["hard_constraints"]:
        t = hc["test"]
        hit, verified, detail = False, False, ""
        if t == "land_status_disputed" and land and land["land_status"] == "disputed":
            hit = True
            detail = "cadastral record marks an affected parcel as disputed"
            verified = _layer_verified(db, [p.get("source_dataset_version_id")
                                            for p in land["parcels"]
                                            if p["ownership_category"] == "disputed"])
        if t == "env_blocking" and env and env.get("blocking"):
            hit = True
            vids = [i.get("source_dataset_version_id") for i in env["intersections"]
                    if i["action"] == "prohibited_without_clearance"]
            verified = _layer_verified(db, vids)
            detail = "; ".join(env.get("blocking_reasons") or [])
        if t == "permission_rejected" and perm:
            rej = [i for i in perm["items"] if i["verification"].get("status") == "rejected"]
            if rej:
                hit, verified = True, True  # recorded by an authorised officer (M18)
                detail = ", ".join(f"{i['rule_id']} ({i['verification']['evidence_reference']})"
                                   for i in rej)
        if t == "m12_not_suitable" and m12 and m12["status"] == "not_suitable":
            hit = True
            failed = {r["id"] for r in m12["rejection_explanations"]}
            sources = rec.get("parameter_sources", {})
            params = {r["rule"].split(" ")[0] for r in m12["rejection_explanations"]}
            verified = all(sources.get(p, "").startswith("engineer-supplied") for p in params)
            detail = f"failed {', '.join(sorted(failed))}"
        if hit:
            entry = {"constraint": hc["id"], "label": hc["label"], "source": hc["source"],
                     "detail": detail, "verified": verified}
            (hits_verified if verified else hits_unverified).append(entry)

    missing_required = [k for k in rules["required_evidence"] if not ev.get(k)]
    missing_recommended = [k for k in rules.get("recommended_evidence", [])
                           if k != "mcda" and not ev.get(k)]
    if "mcda" in rules.get("recommended_evidence", []) and score is None:
        missing_recommended.append("mcda")

    crit = rules["critical_hazards"].get(c.structure_type, [])
    block = set(rules["hazard_block_categories"])
    crit_unresolved, moderate = [], []
    if hz:
        for name, h in hz["hazards"].items():
            if h["category"] == "not_applicable":
                continue
            if name in crit and (h["category"] in block or h["category"] == "unknown"):
                crit_unresolved.append((name, h["category"]))
            elif h["category"] in block:
                crit_unresolved.append((name, h["category"]))
            elif h["category"] in ("moderate", "unknown"):
                moderate.append((name, h["category"]))

    # ---- decision -------------------------------------------------------------------
    if hits_verified:
        status = "excluded_by_verified_constraint"
        lines += [f"Excluded: {h['label']} ({h['detail']})." for h in hits_verified]
    elif missing_required:
        status = "insufficient_data"
        lines.append("Required evidence missing: " + ", ".join(missing_required) + ".")
    elif crit_unresolved or hits_unverified:
        status = "further_investigation_required"
        lines += [f"Critical hazard '{n}' is {cat}; it must be resolved before ranking "
                  "matters." for n, cat in crit_unresolved]
        lines += [f"Possible constraint (not yet verified): {h['label']} ({h['detail']})."
                  for h in hits_unverified]
    else:
        status = None
    for n, cat in crit_unresolved:
        issues.append({"issue": f"{n} hazard {cat}", "source": "M15", "severity": "critical",
                       "action": (hz or {}).get("recommended_investigations", [None])[0]})
    for h in hits_unverified:
        issues.append({"issue": h["label"], "source": h["source"], "severity": "critical",
                       "action": "Verify against authorised records or by the competent "
                                 "officer"})
    for n, cat in moderate:
        issues.append({"issue": f"{n} hazard {cat}", "source": "M15", "severity": "moderate",
                       "action": "Investigate during field verification"})
    if m12 and m12["status"] == "conditionally_suitable":
        issues.append({"issue": "Preferred engineering conditions not met or unknown",
                       "source": "M12", "severity": "moderate",
                       "action": ", ".join(p["param"] for p in m12["missing_parameters"])
                       or "review preferred conditions"})
    if env:
        for f in env.get("required_review_flags", []):
            issues.append({"issue": f"Environmental review: {f['category']}", "source": "M16",
                           "severity": "moderate", "action": f.get("reviewing_authority")
                           or f.get("detail")})
    if land and land["land_status"] in ("private", "mixed", "unknown", "forest"):
        issues.append({"issue": f"Land status {land['land_status']}", "source": "M17",
                       "severity": "moderate", "action": "Verify records; settle land route"})
    if perm:
        pend = [i["rule_id"] for i in perm["items"] if i["verification"].get("status") not in
                ("verified_obtained", "verified_not_required")]
        if pend:
            issues.append({"issue": f"{len(pend)} permission requirement(s) not verified",
                           "source": "M18", "severity": "moderate",
                           "action": "Obtain or confirm with the named departments"})
    for k in missing_recommended:
        issues.append({"issue": f"Evidence not yet produced: {k}", "source": "M19",
                       "severity": "moderate", "action": f"Run the {k} analysis"})

    if status is None:
        moderate_issues = [i for i in issues if i["severity"] == "moderate"]
        threshold = rules["recommend_min_score"]
        if moderate_issues:
            status = "conditionally_suitable"
            lines.append(f"{len(moderate_issues)} issue(s) must be addressed during field "
                         "verification.")
        elif score is None or score < threshold:
            status = "conditionally_suitable"
            lines.append(f"Suitability score {score} is below the {threshold} threshold or "
                         "unavailable.")
        else:
            status = "recommended_for_field_verification"
            lines.append(f"No unresolved hazards, restrictions or open issues; score {score} "
                         f"≥ {threshold}.")
    if score is not None and status in ("further_investigation_required",
                                        "excluded_by_verified_constraint"):
        lines.append(f"Suitability score {score} was not allowed to override the issues "
                     "above.")
    return {"candidate_code": c.candidate_code, "structure_type": c.structure_type,
            "status": status, "status_label": LABELS[status], "score": score,
            "explanation": lines, "unresolved_issues": issues,
            "constraints": {"verified": hits_verified, "unverified": hits_unverified},
            "evidence_references": refs, "missing_evidence": missing_required +
            missing_recommended}
