"""M24 physical demonstration miniatures: checks, STL/3MF/ZIP exports, preview."""

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request, Response

from app.api.deps import DB, Config, ProjectContext, require_project
from app.core.exceptions import NotFoundError
from app.core.permissions import Permission
from app.ingest.storage import ObjectStore
from app.physical import miniature as mini
from app.services import audit

router = APIRouter(prefix="/projects/{project_id}/physical", tags=["physical export"])
Reader = Annotated[ProjectContext, Depends(require_project(Permission.PROJECT_READ))]


class Opts:
    def __init__(self, result_id: uuid.UUID | None = None, design_id: uuid.UUID | None = None,
                 radius_m: Annotated[float, Query(gt=50, le=3000)] = 300.0,
                 scale_denominator: Annotated[float | None, Query(ge=50, le=200000)] = None,
                 target_width_mm: Annotated[float, Query(ge=40, le=600)] = 160.0,
                 vertical_exaggeration: Annotated[float, Query(ge=1, le=20)] = 3.0,
                 base_thickness_mm: Annotated[float, Query(ge=1, le=50)] = 5.0,
                 min_feature_mm: Annotated[float, Query(ge=0.2, le=5)] = 1.0,
                 clearance_mm: Annotated[float, Query(ge=0, le=2)] = 0.3):
        self.p = {k: v for k, v in locals().items() if k != "self" and v is not None}


def _build(ctx, db, settings, cid, o: Opts):
    return mini.build(db, ObjectStore(settings.storage_dir), ctx.project.id, cid, o.p)


def _log(db, ctx, request, cid, fmt, meta):
    audit.record(db, "physical.export", actor=ctx.auth.user, request=request,
                 entity_type="candidate_site", entity_id=cid, project_id=ctx.project.id,
                 organization_id=ctx.project.organization_id,
                 details={"format": fmt, "scale": meta["horizontal_scale"],
                          "design_id": meta["sources"]["design_id"]})
    db.commit()


@router.get("/candidates/{candidate_id}/check")
def check(candidate_id: uuid.UUID, ctx: Reader, db: DB, settings: Config,
          o: Annotated[Opts, Depends()]):
    """Model metadata: scale, extents, per-part watertight/printability checks."""
    return _build(ctx, db, settings, candidate_id, o)["meta"]


@router.get("/candidates/{candidate_id}/preview.png")
def preview(candidate_id: uuid.UUID, ctx: Reader, db: DB, settings: Config,
            o: Annotated[Opts, Depends()]):
    out = _build(ctx, db, settings, candidate_id, o)
    return Response(mini.preview_png(out["top_mm"], out["parts"], out["dx"], out["meta"]),
                    media_type="image/png")


@router.get("/candidates/{candidate_id}/miniature.{fmt}")
def export(candidate_id: uuid.UUID, fmt: Literal["zip", "3mf"], request: Request, ctx: Reader,
           db: DB, settings: Config, o: Annotated[Opts, Depends()]):
    out = _build(ctx, db, settings, candidate_id, o)
    code = out["meta"]["candidate_code"] or "site"
    _log(db, ctx, request, candidate_id, fmt, out["meta"])
    if fmt == "3mf":
        data, mt = mini.export_3mf(out["parts"]), "model/3mf"
    else:
        data, mt = mini.bundle(out), "application/zip"
    return Response(data, media_type=mt, headers={
        "Content-Disposition": f'attachment; filename="jalniva_{code}_miniature.{fmt}"',
        "X-Model-Label": "demonstration-miniature"})


@router.get("/candidates/{candidate_id}/parts/{part}.stl")
def part_stl(candidate_id: uuid.UUID, part: str, request: Request, ctx: Reader, db: DB,
             settings: Config, o: Annotated[Opts, Depends()]):
    out = _build(ctx, db, settings, candidate_id, o)
    m = out["parts"].get(part)
    if m is None:
        raise NotFoundError("Part not in this model", details={"parts": list(out["parts"])})
    _log(db, ctx, request, candidate_id, f"stl:{part}", out["meta"])
    return Response(m.export(file_type="stl"), media_type="model/stl", headers={
        "Content-Disposition": f'attachment; filename="{part}.stl"'})
