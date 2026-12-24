"""M14 site ranking: trained model when one exists, otherwise the M13 baseline."""

from typing import Any

import joblib
import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import ValidationAppError
from app.ingest.storage import ObjectStore
from app.mcda.service import exclusions
from app.ml import features as fx
from app.ml import train as tr
from app.models.geo import CandidateSite
from app.models.hydro import AnalysisResult
from app.models.ml import RankingModel

DAM_LIKE = {"check_dam", "percolation_tank", "farm_pond"}


def field_checks(c: CandidateSite, row: dict[str, float], reasons: list[str]) -> list[str]:
    """Investigations that would close the evidence gaps for this site."""
    checks = ["Walk-over survey to confirm the site, access and channel/terrain conditions."]
    miss = {k for k, v in row.items() if not np.isfinite(v)}
    if "gw_depth_m" in miss:
        checks.append("Measure depth to water in nearby wells (pre- and post-monsoon).")
    if "infiltration_index" in miss or "recharge_index" in miss:
        checks.append("Run infiltration tests (e.g. double-ring) at the site.")
    if "land_feasibility" in miss:
        checks.append("Verify land records (e.g. Chitta, Adangal, FMB sketch) with the "
                      "revenue department.")
    if "environmental_risk" in miss:
        checks.append("Screen against forest, protected-area and wetland boundaries.")
    if "hazards_unknown" in miss or (np.isfinite(row.get("hazards_unknown", np.nan))
                                     and row["hazards_unknown"] > 0):
        checks.append("Collect evidence for unresolved hazards (flood marks, slope stability, "
                      "erosion) before design.")
    if "runoff_mm" in miss:
        checks.append("Confirm catchment runoff with local rainfall records.")
    if c.structure_type in DAM_LIKE:
        checks.append("Topographic survey of the site and submergence area.")
        checks.append("Geotechnical investigation of foundation and embankment soils.")
    if "catchment_incomplete" in (c.flags or []):
        checks.append("Verify the catchment boundary (the DEM did not cover all of it).")
    if reasons:
        checks.append("Resolve the exclusion reasons listed before further work.")
    return checks


def uncertainty_class(completeness: float, rank_shift: int | None, spread: float | None
                      ) -> str:
    if completeness < 0.5 or (rank_shift or 0) >= 3 or (spread or 0) >= 0.25:
        return "high"
    if completeness < 0.8 or (rank_shift or 0) >= 1 or (spread or 0) >= 0.12:
        return "moderate"
    return "low"


def latest_mcda(db: Session, project_id, result_id=None) -> AnalysisResult:
    q = select(AnalysisResult).where(AnalysisResult.project_id == project_id,
                                     AnalysisResult.kind == "mcda")
    if result_id:
        q = q.where(AnalysisResult.id == result_id)
    r = db.scalar(q.order_by(AnalysisResult.created_at.desc()))
    if r is None:
        raise ValidationAppError("No M13 MCDA result found; run /mcda/run first (it is the "
                                 "baseline ranking)")
    return r


def rank(db: Session, store: ObjectStore, cands: list[CandidateSite], *,
         model: RankingModel | None, mcda: AnalysisResult | None,
         exclusion_cfg: dict[str, Any]) -> dict[str, Any]:
    rows, srcs = zip(*[fx.features_for(db, c) for c in cands], strict=True)
    mc = {r["candidate_id"]: r for r in (mcda.result.get("ranking", []) if mcda else [])}
    mc_ex = {e["candidate_id"]: e["reasons"] for e in (mcda.result.get("excluded", [])
                                                       if mcda else [])}
    pred = None
    if model is not None:
        m = joblib.load(store.resolve(model.model_uri))
        pred = tr.predict(m, fx.matrix(list(rows)))
    items = []
    for i, c in enumerate(cands):
        row = rows[i]
        reasons = sorted(set(exclusions(db, c, exclusion_cfg) + mc_ex.get(str(c.id), [])))
        comp = fx.completeness(row)
        item: dict[str, Any] = {"candidate_id": str(c.id), "candidate_code": c.candidate_code,
                                "structure_type": c.structure_type,
                                "evidence_completeness": comp, "rejection_reasons": reasons,
                                "sources": srcs[i]}
        if pred is not None:
            p, s = float(pred["probability"][i]), float(pred["spread"][i])
            top = np.argsort(-np.abs(pred["shap"][i]))[:5]
            item.update(score=round(100 * p, 2), uncertainty={
                "class": uncertainty_class(comp, None, s), "probability_spread": round(s, 4)},
                explanation=[{"feature": fx.FEATURES[j],
                              "value": None if not np.isfinite(row[fx.FEATURES[j]])
                              else row[fx.FEATURES[j]],
                              "shap": round(float(pred["shap"][i][j]), 4)} for j in top])
        else:
            m13 = mc.get(str(c.id))
            if m13 is None and not reasons:
                reasons = ["Not included in the M13 result used as baseline"]
                item["rejection_reasons"] = reasons
            shift = m13.get("max_rank_shift_in_sensitivity") if m13 else None
            item.update(score=m13["score"] if m13 else None,
                        uncertainty={"class": uncertainty_class(comp, shift, None),
                                     "max_rank_shift_in_sensitivity": shift},
                        explanation=[{"criterion": k, "contribution": v}
                                     for k, v in sorted((m13 or {}).get("contributions", {})
                                                        .items(), key=lambda kv: -kv[1])])
        item["recommended_field_checks"] = field_checks(c, row, reasons)
        items.append(item)
    ranked = sorted([x for x in items if not x["rejection_reasons"] and x["score"] is not None],
                    key=lambda x: (-x["score"], x["candidate_code"] or ""))
    for n, x in enumerate(ranked, start=1):
        x["rank"] = n
    rejected = [x | {"rank": None} for x in items if x not in ranked]
    return {"ranking": ranked, "not_ranked": rejected}
