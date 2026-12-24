"""M34 Geospatial Agent: layers, datasets, site locations and village look-ups."""

from geoalchemy2.shape import to_shape
from sqlalchemy import func, select

from app.agents.base import Agent, AgentContext
from app.core.exceptions import NotFoundError
from app.models.geo import AdministrativeBoundary, CandidateSite, Dataset, Watershed
from app.services.layers import LAYERS

agent = Agent(
    name="geospatial",
    purpose="Report what spatial data the project holds and where sites are.",
    guardrails=["Counts and locations come from the spatial database as loaded.",
                "Demonstration layers and boundaries are labelled as such."],
)


def site_by_code(ctx: AgentContext, code: str) -> CandidateSite:
    c = ctx.db.scalar(select(CandidateSite).where(CandidateSite.project_id == ctx.project_id,
                                                  func.upper(CandidateSite.candidate_code) ==
                                                  code.upper()))
    if c is None:
        raise NotFoundError(f"No candidate site {code} in this project")
    return c


@agent.tool("layer_summary", "Feature counts per project layer and registered datasets.",
            {"type": "object", "properties": {}})
def layer_summary(ctx):
    counts = {}
    for name, spec in LAYERS.items():
        model = spec.model
        if not hasattr(model, "project_id"):
            continue
        counts[name] = ctx.db.scalar(select(func.count()).select_from(model).where(
            model.project_id == ctx.project_id)) or 0
    ds = list(ctx.db.scalars(select(Dataset).where(Dataset.project_id == ctx.project_id)))
    return {"answer": {"layers": counts,
                       "datasets": [{"name": d.name, "kind": d.kind, "source": d.source_name,
                                     "demonstration": d.is_demo} for d in ds]},
            "citations": [{"layer": k} for k in counts] + [{"dataset_id": str(d.id)}
                                                            for d in ds]}


@agent.tool("site_location", "Coordinates, containing administrative units and watershed of "
            "a site.", {"type": "object", "required": ["candidate_code"],
                        "properties": {"candidate_code": {"type": "string"}}})
def site_location(ctx, candidate_code: str):
    c = site_by_code(ctx, candidate_code)
    pt = to_shape(c.geom)
    units = ctx.db.execute(select(AdministrativeBoundary.level, AdministrativeBoundary.name,
                                  AdministrativeBoundary.is_demo).join(
        CandidateSite, CandidateSite.id == c.id).where(
        func.ST_Contains(AdministrativeBoundary.geom, CandidateSite.geom))).all()
    ws = ctx.db.get(Watershed, c.watershed_id) if c.watershed_id else None
    return {"answer": {"candidate_code": c.candidate_code, "structure_type": c.structure_type,
                       "latitude": round(pt.y, 5), "longitude": round(pt.x, 5),
                       "administrative_units": [{"level": lv, "name": n, "demonstration": d}
                                                for lv, n, d in units],
                       "watershed": ws.name if ws else None,
                       "demonstration": c.is_demo},
            "citations": [{"candidate_site_id": str(c.id)}]}


@agent.tool("sites_in_village", "Candidate sites inside a named village boundary.",
            {"type": "object", "required": ["village"],
             "properties": {"village": {"type": "string"},
                            "structure_type": {"type": "string"}}})
def sites_in_village(ctx, village: str, structure_type: str | None = None):
    b = ctx.db.scalar(select(AdministrativeBoundary).where(
        func.lower(AdministrativeBoundary.level).in_(("village", "revenue_village")),
        func.lower(AdministrativeBoundary.name) == village.lower()).limit(1))
    if b is None:
        raise NotFoundError(f"No village boundary named '{village}' is loaded")
    q = select(CandidateSite).join(AdministrativeBoundary,
                                   AdministrativeBoundary.id == b.id).where(
        CandidateSite.project_id == ctx.project_id,
        func.ST_Contains(AdministrativeBoundary.geom, CandidateSite.geom))
    if structure_type:
        q = q.where(CandidateSite.structure_type == structure_type)
    rows = list(ctx.db.scalars(q.order_by(CandidateSite.suitability_score.desc().nulls_last())))
    return {"answer": {"village": b.name, "boundary_demonstration": b.is_demo,
                       "sites": [{"candidate_code": c.candidate_code,
                                  "structure_type": c.structure_type,
                                  "suitability_score": c.suitability_score} for c in rows]},
            "citations": [{"boundary_id": str(b.id)}]}


def village_names(ctx: AgentContext) -> list[str]:
    return [n for (n,) in ctx.db.execute(select(AdministrativeBoundary.name).where(
        func.lower(AdministrativeBoundary.level).in_(("village", "revenue_village"))))]
