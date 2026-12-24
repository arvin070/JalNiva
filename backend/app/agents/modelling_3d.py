"""M34 3D Modelling Agent: whether a conceptual 3D model of a site can be shown, and where."""

from sqlalchemy import select

from app.agents.base import Agent
from app.agents.geospatial import site_by_code
from app.models.design import DesignRecord
from app.services.site_params import latest_result

agent = Agent(
    name="modelling_3d",
    purpose="Locate the conceptual 3D model (M23) and printable miniature (M24) of a site.",
    guardrails=["3D models are conceptual visualisations, not surveyed or construction models."],
)


@agent.tool("model_for_site", "Availability of the 3D model for a site and how to open it.",
            {"type": "object", "properties": {"candidate_code": {"type": "string"}}})
def model_for_site(ctx, candidate_code: str | None = None):
    if candidate_code:
        c = site_by_code(ctx, candidate_code)
    else:  # the most recently reviewed design's site
        rec = ctx.db.scalar(select(DesignRecord).where(
            DesignRecord.project_id == ctx.project_id,
            DesignRecord.status == "concept_reviewed", DesignRecord.candidate_site_id.isnot(None))
            .order_by(DesignRecord.reviewed_at.desc()).limit(1))
        if rec is None:
            return {"answer": {"available": False, "reason": "No concept-reviewed design yet; "
                               "a 3D model needs a reviewed design and a storage estimate"},
                    "citations": []}
        from app.models.geo import CandidateSite
        c = ctx.db.get(CandidateSite, rec.candidate_site_id)
    ws = latest_result(ctx.db, ctx.project_id, "water_storage", c.id)
    rec = ctx.db.scalar(select(DesignRecord).where(DesignRecord.candidate_site_id == c.id,
                                                   DesignRecord.status == "concept_reviewed")
                        .limit(1))
    missing = [m for m, ok in (("a concept-reviewed design (M20)", rec is not None),
                               ("a water-storage estimate (M21)", ws is not None)) if not ok]
    base = f"/projects/{ctx.project_id}/viz/candidates/{c.id}"
    return {"answer": {"candidate_code": c.candidate_code, "available": not missing,
                       "missing": missing, "viewer": "/model",
                       "downloads": {"glb": f"{base}/model.glb", "gltf": f"{base}/model.gltf",
                                     "miniature_preview":
                                     f"/projects/{ctx.project_id}/physical/candidates/{c.id}/preview.png"}
                       if not missing else {},
                       "label": "conceptual visualisation"},
            "citations": [{"candidate_site_id": str(c.id)}]
            + ([{"design_id": str(rec.id)}] if rec else [])
            + ([{"result_id": ws["_result_id"], "kind": "water_storage"}] if ws else [])}
