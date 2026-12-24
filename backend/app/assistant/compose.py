"""Deterministic answers (English and Tamil) from tool outputs.

Every number printed here is taken from a tool output. The Tamil wording is a provisional
translation for review by Tamil-speaking officers.
"""

from typing import Any

from app.letters.service import inr

STRUCT_TA = {"check_dam": "தடுப்பணை", "farm_pond": "பண்ணைக் குட்டை",
             "percolation_tank": "கசிவுநீர்க் குட்டை", "recharge_structure": "நீர் செறிவூட்டும் அமைப்பு"}


def _n(x: Any, d: int = 0) -> str:
    return "—" if x is None else f"{x:,.{d}f}"


def _s(lang: str, key: str | None) -> str:
    if not key:
        return ""
    return STRUCT_TA.get(key, key) if lang == "ta" else key.replace("_", " ")


def L(lang: str, en: str, ta: str) -> str:
    return ta if lang == "ta" else en


def compose(state: dict) -> tuple[str, list[str]]:
    lang, intent = state["language"], state["intent"]
    ents = state.get("entities", {})
    notes = ents.get("_notes", [])
    res = {f"{r['agent']}.{r['tool']}": r for r in state.get("results", [])}
    ok = {k: r["output"] for k, r in res.items() if r.get("ok")}
    lines: list[str] = []
    warnings: list[str] = []
    for r in state.get("results", []):
        if not r.get("ok"):
            k = f"{r['agent']}.{r['tool']}"
            warnings.append(L(lang, f"{k} could not run: {r['error']}",
                              f"{k} இயங்கவில்லை: {r['error']}"))

    if intent == "help" or (not state.get("results") and not state.get("retrieval")
                            and not notes):
        lines.append(L(lang,
                       "I can find and compare candidate sites, report runoff, storage, risks and "
                       "land status, check permissions and schedules, suggest a budget "
                       "portfolio, show the 3D model and draft letters (drafts only). "
                       "Example: 'Compare CD-0001 and PT-0002'.",
                       "வேட்பு இடங்களைக் கண்டறிதல், ஒப்பிடுதல், நீரோட்டம், சேமிப்பு, அபாயம், நில "
                       "நிலை, அனுமதி நிலை, அட்டவணை, நிதிக்குள் திட்டம், 3D மாதிரி மற்றும் கடித "
                       "வரைவு (வரைவு மட்டும்) ஆகியவற்றில் உதவ முடியும்."))

    if intent == "find_sites":
        st = ents.get("structure_type")
        if "no_village_named" in notes:
            warnings.append(L(lang, "No village was named and none is selected, so the whole "
                                    "project area is covered.",
                              "கிராமம் குறிப்பிடப்படவில்லை; முழு திட்டப் பகுதியும் "
                              "கணக்கில் எடுக்கப்பட்டது."))
        v = ok.get("geospatial.sites_in_village")
        if v:
            a = v["answer"]
            lines.append(L(lang, f"{len(a['sites'])} candidate site(s) inside {a['village']}"
                                 + (f" of type {_s(lang, st)}" if st else "") + ":",
                           f"{a['village']} கிராமத்தில் {len(a['sites'])} வேட்பு இடங்கள்:"))
            lines += [f"• {s['candidate_code']} ({_s(lang, s['structure_type'])}), "
                      f"{L(lang, 'indicator', 'குறியீடு')} {_n(s['suitability_score'], 1)}"
                      for s in a["sites"][:10]]
            if a["boundary_demonstration"]:
                warnings.append("Village boundary is DEMONSTRATION data.")
        t = ok.get("site_selection.top_candidates")
        if t:
            rows = t["answer"]
            if not rows:
                lines.append(L(lang, f"No ranked {_s(lang, st) or 'candidate'} sites in the "
                                     "latest ranking.",
                               f"சமீபத்திய தரவரிசையில் {_s(lang, st)} இடங்கள் இல்லை."))
            else:
                lines.append(L(lang, f"Highest-ranked {_s(lang, st) + ' ' if st else ''}sites "
                                     "(screening ranking, not an approval):",
                               f"உயர் தரவரிசை {_s(lang, st)} இடங்கள் (முன்னாய்வு மட்டும், "
                               "ஒப்புதல் அல்ல):"))
                lines += [f"{x['rank']}. {x['candidate_code']} ({_s(lang, x['structure_type'])})"
                          f" — {L(lang, 'score', 'மதிப்பெண்')} {_n(x['score'], 1)}"
                          for x in rows]
            warnings.append(L(lang, "Every site still needs field verification.",
                              "ஒவ்வொரு இடமும் களச் சரிபார்ப்பு தேவை."))

    elif intent == "budget_plan":
        if "no_amount" in notes:
            lines.append(L(lang, "Please state the budget, e.g. 'within Rs. 50 lakhs'.",
                           "நிதியைக் குறிப்பிடவும், எ.கா. 'ரூ. 50 லட்சத்திற்குள்'."))
        w = ok.get("cost_optimization.budget_what_if")
        base = ok.get("cost_optimization.compare_portfolios")
        if w:
            a = w["answer"]
            lines.append(L(lang, f"Portfolios within {inr(a['budget'])} (what-if, not saved; "
                                 f"stored run used {inr(a['stored_budget'])}):",
                           f"{inr(a['budget'])} நிதிக்குள் திட்டங்கள் (மாதிரி கணிப்பு, சேமிக்கப்"
                           "படவில்லை):"))
            for name, p in a["portfolios"].items():
                if "total_cost" in p:
                    lines.append(f"• {name.replace('_', ' ')}: {inr(p['total_cost'])}, "
                                 f"{_n(p['water_conserved_m3'])} m³"
                                 + (f"; + {', '.join(p['added'])}" if p["added"] else "")
                                 + (f"; − {', '.join(p['dropped'])}" if p["dropped"] else ""))
                else:
                    lines.append(f"• {name.replace('_', ' ')}: {p.get('status')}")
        if base and "DEMONSTRATION" in str(base["answer"].get("label", "")):
            warnings.append("Costs in this portfolio use DEMONSTRATION rates.")
        if w or base:
            warnings.append(L(lang, "Decision support only; not a sanction or allocation.",
                              "முடிவு ஆதரவு மட்டும்; நிதி ஒப்புதல் அல்ல."))

    elif intent == "private_land":
        r = ok.get("land_legal.sites_by_land_status")
        if r:
            a = r["answer"]
            inv = a["involving_private_land"]
            n = sum(len(v) for v in inv.values())
            lines.append(L(lang, f"{n} analysed site(s) involve private or mixed land.",
                           f"{n} இடங்களில் தனியார் அல்லது கலப்பு நிலம் உள்ளது."))
            for status, sites in inv.items():
                lines.append(f"• {status}: " + ", ".join(s["candidate_code"] for s in sites))
            unk = a["by_status"].get("unknown", [])
            if unk:
                lines.append(L(lang, f"{len(unk)} site(s) have unknown ownership (no parcel data "
                                     "covers them), so private land is not ruled out.",
                               f"{len(unk)} இடங்களின் நில உரிமை தெரியவில்லை."))
            warnings.append(a["note"])

    elif intent == "draft_letter":
        r = res.get("documentation.draft_letter")
        if r and r.get("ok"):
            a = r["output"]["answer"]
            lines.append(L(lang, f"Draft created: {a['title']} (status {a['status']}). "
                                 f"{len(a['missing_fields'])} field(s) are missing and "
                                 f"{len(a['unverified_fields'])} need verification.",
                           f"வரைவு உருவாக்கப்பட்டது: {a['title']}. {len(a['missing_fields'])} "
                           "விவரங்கள் இல்லை."))
            lines.append(a["next"])
            if "letter_site_from_design" in notes:
                warnings.append(L(lang, "No site was named; the site of the latest design "
                                        "was used.", "இடம் குறிப்பிடப்படவில்லை; சமீபத்திய "
                                        "வடிவமைப்பின் இடம் பயன்படுத்தப்பட்டது."))
        elif r and r.get("denied"):
            lines.append(L(lang, f"No letter was drafted: {r['error']}.",
                           f"கடிதம் வரையப்படவில்லை: {r['error']}."))

    elif intent == "compare_sites":
        if "compare_top_ranked" in notes:
            warnings.append(L(lang, "Sites were not named; the three highest-ranked sites "
                                    "are compared.", "இடங்கள் குறிப்பிடப்படவில்லை; முதல் மூன்று "
                                    "இடங்கள் ஒப்பிடப்பட்டன."))
        if "compare_no_sites" in notes:
            lines.append(L(lang, "Name at least two site codes, e.g. CD-0001 and PT-0002.",
                           "குறைந்தது இரண்டு இடக் குறியீடுகளைக் குறிப்பிடவும்."))
        c = ok.get("site_selection.compare_candidates")
        if c:
            store = {r["args"]["candidate_code"]: r["output"]["answer"]
                     for r in state["results"] if r["tool"] == "site_storage" and r.get("ok")}
            for x in c["answer"]:
                s = store.get(x["candidate_code"])
                lines.append(f"• {x['candidate_code']}: {L(lang, 'rank', 'தரவரிசை')} "
                             f"{x['rank'] if x['rank'] is not None else '—'}, "
                             f"{L(lang, 'score', 'மதிப்பெண்')} {_n(x['score'], 1)}"
                             + (f", {L(lang, 'storage', 'சேமிப்பு')} "
                                f"{_n(s['gross_storage_m3'])} m³" if s and
                                s.get("gross_storage_m3") is not None else "")
                             + (f"; {L(lang, 'not ranked', 'தரவரிசையில் இல்லை')}: "
                                f"{'; '.join(x['rejection_reasons'])}"
                                if x.get("rejection_reasons") else ""))

    elif intent == "show_3d":
        m = ok.get("modelling_3d.model_for_site")
        if m:
            a = m["answer"]
            if a.get("available"):
                lines.append(L(lang, f"A conceptual 3D model of {a['candidate_code']} is "
                                     "available. Open it in the 3D viewer, or download it "
                                     f"(GLB: {a['downloads']['glb']}).",
                               f"{a['candidate_code']} இன் 3D மாதிரி கிடைக்கிறது; 3D "
                               "பார்வையாளரில் திறக்கவும்."))
            else:
                lines.append(L(lang, "No 3D model yet: " + (a.get("reason") or "needs "
                                                           + " and ".join(a.get("missing", []))),
                               "3D மாதிரி இன்னும் இல்லை."))
            warnings.append(L(lang, "3D models are conceptual visualisations, not surveys.",
                              "3D மாதிரி கருத்துரு மட்டும்; அளவீடு அல்ல."))

    elif intent == "hydrology":
        r = ok.get("hydrology.runoff_summary")
        if r:
            for label, x in r["answer"].items():
                mm = x.get("runoff_mm")
                if isinstance(mm, dict):
                    lines.append(f"• {label} ({x.get('season') or ''}): "
                                 f"{L(lang, 'median', 'நடுநிலை')} {_n(mm.get('median'), 1)} mm, "
                                 f"{L(lang, '75% dependable', '75% நம்பகமான')} "
                                 f"{_n(mm.get('dependable_75pct'), 1)} mm "
                                 f"{L(lang, 'over', 'பரப்பு')} {_n(x.get('area_km2'), 2)} km²")
                else:
                    lines.append(f"• {label}: {_n(mm, 1)} mm "
                                 f"{L(lang, 'over', 'பரப்பு')} {_n(x.get('area_km2'), 2)} km²")
                warnings += [w for w in x.get("warnings", []) if isinstance(w, str)][:2]
        for rr in state["results"]:
            if rr["tool"] == "site_storage" and rr.get("ok"):
                a = rr["output"]["answer"]
                rg = a.get("recharge_range_m3")
                lines.append(f"• {a['candidate_code']}: {L(lang, 'gross storage', 'மொத்த சேமிப்பு')}"
                             f" {_n(a['gross_storage_m3'])} m³"
                             + (f", {L(lang, 'recharge', 'செறிவூட்டல்')} {_n(rg[0])}–{_n(rg[1])} m³"
                                if rg else ""))
                warnings += a.get("limitations", [])[:2]
        warnings.append(L(lang, "Runoff and storage are model estimates.",
                          "நீரோட்டம், சேமிப்பு மாதிரிக் கணிப்புகள்."))

    elif intent == "geospatial":
        r = ok.get("geospatial.layer_summary")
        if r:
            a = r["answer"]
            lines.append(L(lang, "Project layers:", "திட்ட அடுக்குகள்:") + " " + ", ".join(
                f"{k} {v}" for k, v in a["layers"].items() if v))
            demo = [d["name"] for d in a["datasets"] if d["demonstration"]]
            if demo:
                warnings.append(f"DEMONSTRATION datasets: {', '.join(demo)}")
        for rr in state["results"]:
            if rr["tool"] == "site_location" and rr.get("ok"):
                a = rr["output"]["answer"]
                lines.append(f"• {a['candidate_code']}: {a['latitude']}, {a['longitude']}"
                             + (f"; {a['watershed']}" if a.get("watershed") else ""))

    elif intent == "environment":
        h = ok.get("environmental_risk.highest_risk")
        if h:
            lines.append(L(lang, "Highest environmental screening risk:",
                           "அதிக சுற்றுச்சூழல் அபாயம் உள்ள இடங்கள்:"))
            lines += [f"• {x['candidate_code']}: {_n(x['risk_score'], 2)}"
                      + (" (blocking)" if x["blocking"] else "") for x in h["answer"]]
        for rr in state["results"]:
            if rr["tool"] == "summarize_candidate" and rr.get("ok"):
                o = rr["output"]
                risk = L(lang, "risk", "அபாயம்")
                lines.append(f"• {o['answer']} ({risk} {_n(o['risk_score'], 2)})")
        warnings.append(L(lang, "Screening is not an environmental clearance.",
                          "இது சுற்றுச்சூழல் அனுமதி அல்ல."))

    elif intent == "permissions":
        r = ok.get("land_legal.permission_status")
        if r:
            a = r["answer"]
            t = a["totals"]
            lines.append(L(lang, f"{t['cases']} permission case(s): {t['open']} open, "
                                 f"{t['overdue']} overdue, {t['officially_decided']} with a "
                                 "verified official decision.",
                           f"{t['cases']} அனுமதி வழக்குகள்: {t['open']} நிலுவை, "
                           f"{t['officially_decided']} அதிகாரப்பூர்வ முடிவு."))
            if a["missing_documents"]:
                lines.append(L(lang, "Missing documents: ", "இல்லாத ஆவணங்கள்: ") + "; ".join(
                    f"{m['rule_id']} – {m['name']}" for m in a["missing_documents"][:6]))
            warnings.append(a["notice"])

    elif intent == "schedule":
        if "no_plan" in notes:
            lines.append(L(lang, "No execution plan exists yet (M28).",
                           "செயல்படுத்தும் திட்டம் இன்னும் இல்லை."))
        c = ok.get("execution_planning.critical_path")
        if c:
            a = c["answer"]
            lines.append(L(lang, f"Estimated finish {a['finish_date']} "
                                 f"({a['duration_days']} days). Critical path: ",
                           f"மதிப்பிடப்பட்ட நிறைவு {a['finish_date']}. முக்கியப் பாதை: ")
                         + " → ".join(t["id"] for t in a["critical_path"]))
            if not a["complete"]:
                warnings.append(f"Plan inputs missing: {', '.join(a['missing_parameters'])}")
        m = ok.get("execution_planning.maintenance_calendar")
        if m:
            ev = m["answer"].get("events", [])[:4]
            if ev:
                lines.append(L(lang, "Next maintenance: ", "அடுத்த பராமரிப்பு: ") + "; ".join(
                    f"{e['date']} {e.get('activity', e['id'])}" for e in ev))

    elif intent == "design":
        if "no_design" in notes:
            lines.append(L(lang, "No design found for that request.", "வடிவமைப்பு இல்லை."))
        d = ok.get("engineering_design.derived_quantities")
        s = ok.get("engineering_design.review_status")
        if s:
            lines.append(L(lang, f"Design status: {s['answer']['status']} "
                                 f"(revision {s['answer']['revision']}).",
                           f"வடிவமைப்பு நிலை: {s['answer']['status']}."))
        if d:
            lines += [f"• {k.replace('_', ' ')}: {_n(v.get('value'), 2)} {v.get('unit') or ''}"
                      for k, v in d["answer"].items()
                      if isinstance(v, dict) and v.get("status") == "computed"][:8]
        warnings.append(L(lang, "Conceptual design only; not a safety certification.",
                          "கருத்துரு வடிவமைப்பு மட்டும்; பாதுகாப்புச் சான்று அல்ல."))

    elif intent == "documents":
        hits = state.get("retrieval", [])
        if not hits:
            lines.append(L(lang, "No authorised document passage matches the question.",
                           "பொருந்தும் ஆவணப் பகுதி இல்லை."))
        for h in hits[:3]:
            lines.append(f"• {h['title']} (v{h['version']}): “{h['text'][:300].strip()}”")
        if hits:
            from app.assistant.rag import NOTE
            warnings.append(NOTE)

    if not lines:
        lines.append(L(lang, "I could not answer from the stored project records.",
                       "சேமிக்கப்பட்ட பதிவுகளிலிருந்து பதில் அளிக்க இயலவில்லை."))
    if lang == "ta":
        warnings.append("Tamil wording is provisional and should be reviewed.")
    return "\n".join(lines), list(dict.fromkeys(warnings))
