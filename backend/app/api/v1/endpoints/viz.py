"""M23 parametric 3D visualisation: scene manifest, GLB/glTF export, cross-section."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response

from app.api.deps import DB, Config, ProjectContext, require_project
from app.core.exceptions import DependencyUnavailableError
from app.core.permissions import Permission
from app.ingest.storage import ObjectStore
from app.viz import blender
from app.viz import scene as vs

router = APIRouter(prefix="/projects/{project_id}/viz", tags=["3D visualisation"])
Reader = Annotated[ProjectContext, Depends(require_project(Permission.PROJECT_READ))]
Radius = Annotated[float, Query(gt=50, le=3000)]
VE = Annotated[float, Query(ge=1, le=10, description="vertical exaggeration")]


def _build(ctx, db, settings, cid, result_id, radius, ve, design_id=None):
    return vs.build(db, ObjectStore(settings.storage_dir), ctx.project.id, cid, result_id,
                    radius, ve, design_id)


@router.get("/candidates/{candidate_id}/manifest")
def manifest(candidate_id: uuid.UUID, ctx: Reader, db: DB, settings: Config,
             result_id: uuid.UUID | None = None, radius_m: Radius = 600.0, ve: VE = 1.0,
             design_id: uuid.UUID | None = None):
    _, meta = _build(ctx, db, settings, candidate_id, result_id, radius_m, ve, design_id)
    return {**meta, "blender_available": blender.available()}


def _name(meta, ext):
    return f"jalniva_{meta['candidate_code'] or 'site'}_conceptual.{ext}"


@router.get("/candidates/{candidate_id}/model.glb")
def glb(candidate_id: uuid.UUID, ctx: Reader, db: DB, settings: Config,
        result_id: uuid.UUID | None = None, radius_m: Radius = 600.0, ve: VE = 1.0,
        design_id: uuid.UUID | None = None):
    scene, meta = _build(ctx, db, settings, candidate_id, result_id, radius_m, ve, design_id)
    return Response(vs.export_glb(scene, meta), media_type="model/gltf-binary",
                    headers={"Content-Disposition": f'attachment; filename="{_name(meta, "glb")}"',
                             "X-Model-Label": "conceptual-visualisation"})


@router.get("/candidates/{candidate_id}/model.gltf")
def gltf(candidate_id: uuid.UUID, ctx: Reader, db: DB, settings: Config,
         result_id: uuid.UUID | None = None, radius_m: Radius = 600.0, ve: VE = 1.0,
         design_id: uuid.UUID | None = None):
    scene, meta = _build(ctx, db, settings, candidate_id, result_id, radius_m, ve, design_id)
    return Response(vs.export_gltf(scene, meta), media_type="model/gltf+json",
                    headers={"Content-Disposition":
                             f'attachment; filename="{_name(meta, "gltf")}"'})


@router.get("/candidates/{candidate_id}/cross-section")
def cross_section(candidate_id: uuid.UUID, ctx: Reader, db: DB, settings: Config,
                  result_id: uuid.UUID | None = None,
                  half_width_m: Annotated[float, Query(gt=10, le=2000)] = 150.0):
    return vs.cross_section(db, ObjectStore(settings.storage_dir), ctx.project.id,
                            candidate_id, result_id, half_width_m)


@router.get("/candidates/{candidate_id}/render.png")
def render(candidate_id: uuid.UUID, ctx: Reader, db: DB, settings: Config,
           result_id: uuid.UUID | None = None, radius_m: Radius = 600.0, ve: VE = 1.0):
    """Optional still image via Blender (only when Blender is installed on the server)."""
    if not blender.available():
        raise DependencyUnavailableError("Blender is not installed on this server; use the "
                                         "GLB/glTF exports or the web viewer")
    scene, meta = _build(ctx, db, settings, candidate_id, result_id, radius_m, ve)
    png = blender.render_png(vs.export_glb(scene, meta))
    if png is None:
        raise DependencyUnavailableError("Blender did not produce an image")
    return Response(png, media_type="image/png")
