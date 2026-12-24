"""M24 digital project model: one view combining 3D terrain and structure models, designs
and alternatives, survey records, water scenarios, BOQs and project revisions, with a
timeline and measurement tools."""

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from geoalchemy2.shape import to_shape
from pydantic import BaseModel, Field
from pyproj import Geod
from shapely.geometry import LineString, Point
from sqlalchemy import select

from app.api.deps import DB, Config, ProjectContext, require_project
from app.core.exceptions import NotFoundError, ValidationAppError
from app.core.permissions import Permission
from app.ingest.storage import ObjectStore
from app.models.boq import BoqDocument
from app.models.design import DesignRecord, DesignRevision
from app.models.geo import CandidateSite, DatasetVersion, ProjectVersion, Structure, Survey
from app.models.hydro import AnalysisResult
from app.models.scenarios import HydraulicImport
from app.processing.candidates_job import Grid
from app.siting import footprints as fp

router = APIRouter(prefix="/projects/{project_id}/digital-model", tags=["digital project model"])
Reader = Annotated[ProjectContext, Depends(require_project(Permission.PROJECT_READ))]
EVENT_KINDS = ("structure_recommendation", "hazard_screening", "environmental_screening",
               "land_analysis", "permission_checklist", "feasibility_decision", "mcda",
               "site_ranking", "water_storage", "hydro_scenarios")
LAYERS = [{"layer": "terrain", "default_visible": True},
          {"layer": "drainage_path", "default_visible": True},
          {"layer": "proposed_structure", "default_visible": True},
          {"layer": "water_surface", "default_visible": True},
          {"layer": "inundation_boundary", "default_visible": True},
          {"layer": "affected_land_parcel", "default_visible": True},
          {"layer": "existing_structure", "default_visible": True}]
NOTICE = ("Digital project model for planning and demonstration. 3D models are conceptual "
          "visualisations; physical miniatures are demonstration models only; quantities "
          "are preliminary.")


def _ev(at, kind, title, **ref) -> dict:
    return {"at": at.isoformat() if at else None, "kind": kind, "title": title, **ref}


@router.get("")
def digital_model(ctx: Reader, db: DB, candidate_id: uuid.UUID | None = None):
    pid = ctx.project.id
    base = f"/api/v1/projects/{pid}"
    cq = select(CandidateSite).where(CandidateSite.project_id == pid)
    if candidate_id:
        cq = cq.where(CandidateSite.id == candidate_id)
    cands = list(db.scalars(cq.order_by(CandidateSite.candidate_code)))
    ids = {c.id for c in cands}
    storage = db.scalar(select(AnalysisResult).where(
        AnalysisResult.project_id == pid, AnalysisResult.kind == "water_storage")
        .order_by(AnalysisResult.created_at.desc()))
    timeline: list[dict] = []
    sites = []
    for c in cands:
        designs = list(db.scalars(select(DesignRecord).where(
            DesignRecord.project_id == pid, DesignRecord.candidate_site_id == c.id)
            .order_by(DesignRecord.created_at)))
        groups: dict[str, list] = {}
        for d in designs:
            rev = db.scalar(select(DesignRevision).where(
                DesignRevision.record_id == d.id, DesignRevision.revision == d.current_revision))
            groups.setdefault(str(d.alternative_group), []).append({
                "design_id": str(d.id), "title": d.title, "status": d.status,
                "revision": d.current_revision,
                "material": ((rev.inputs if rev else {}).get("material_option") or {}).get(
                    "value"),
                "quantities": {k: x["value"] for k, x in (rev.derived if rev else {}).items()
                               if x.get("status") == "computed"}})
            for r in db.scalars(select(DesignRevision).where(DesignRevision.record_id == d.id)):
                timeline.append(_ev(r.created_at, "design_revision",
                                    f"{c.candidate_code}: design '{d.title}' revision "
                                    f"{r.revision}", design_id=str(d.id),
                                    candidate_id=str(c.id), note=r.change_note))
            if d.reviewed_at:
                timeline.append(_ev(d.reviewed_at, "design_review",
                                    f"{c.candidate_code}: design '{d.title}' {d.status}",
                                    design_id=str(d.id), candidate_id=str(c.id)))
        boqs = []
        for d in designs:
            for b in db.scalars(select(BoqDocument).where(BoqDocument.design_record_id == d.id)):
                boqs.append({"boq_id": str(b.id), "design_id": str(d.id), "status": b.status,
                             "revision": b.revision,
                             "stale": d.current_revision != b.design_revision,
                             "export": {f: f"{base}/boq/{b.id}/export.{f}"
                                        for f in ("csv", "xlsx", "pdf")}})
                for h in b.history:
                    timeline.append({"at": h["at"], "kind": "boq_revision",
                                     "title": f"{c.candidate_code}: BOQ revision "
                                              f"{h['revision']} (design rev. "
                                              f"{h['design_revision']})",
                                     "boq_id": str(b.id), "candidate_id": str(c.id)})
        surveys = [{"survey_id": str(s.id), "surveyed_at": s.surveyed_at.isoformat(),
                    "status": s.status, "gps_accuracy_m": s.gps_accuracy_m,
                    "verified": s.verified_by_id is not None}
                   for s in db.scalars(select(Survey).where(Survey.project_id == pid,
                                                            Survey.candidate_site_id == c.id))]
        for s in surveys:
            timeline.append({"at": s["surveyed_at"], "kind": "survey",
                             "title": f"{c.candidate_code}: field survey ({s['status']})",
                             "candidate_id": str(c.id), "survey_id": s["survey_id"]})
        srow = (storage.result["candidates"].get(str(c.id)) if storage else None) or {}
        has_model = srow.get("status") == "estimated"
        sites.append({
            "candidate_id": str(c.id), "candidate_code": c.candidate_code,
            "structure_type": c.structure_type, "lon": to_shape(c.geom).x,
            "lat": to_shape(c.geom).y, "is_demo": c.is_demo,
            "design_alternatives": list(groups.values()),
            "storage": {"gross_m3": (srow.get("storage") or {}).get("gross_m3"),
                        "usable_m3": (srow.get("storage") or {}).get("usable_m3"),
                        "result_id": str(storage.id)} if srow else None,
            "boqs": boqs, "surveys": surveys,
            "model": {"available": has_model,
                      "reason": None if has_model else "needs an M21 storage estimate with a "
                                                       "reviewed design",
                      "manifest": f"{base}/viz/candidates/{c.id}/manifest",
                      "glb": f"{base}/viz/candidates/{c.id}/model.glb",
                      "gltf": f"{base}/viz/candidates/{c.id}/model.gltf",
                      "miniature_check": f"{base}/physical/candidates/{c.id}/check",
                      "miniature_zip": f"{base}/physical/candidates/{c.id}/miniature.zip",
                      "miniature_3mf": f"{base}/physical/candidates/{c.id}/miniature.3mf",
                      "preview_png": f"{base}/physical/candidates/{c.id}/preview.png"}})
    for r in db.scalars(select(AnalysisResult).where(
            AnalysisResult.project_id == pid, AnalysisResult.kind.in_(EVENT_KINDS))):
        cids = set((r.result or {}).get("candidates", {}) or {})
        if candidate_id and str(candidate_id) not in cids and r.kind != "hydro_scenarios":
            continue
        timeline.append(_ev(r.created_at, "analysis", f"{r.kind.replace('_', ' ')} run",
                            result_id=str(r.id), analysis_kind=r.kind))
    scenario_runs = [{"run_id": str(r.id), "created_at": r.created_at.isoformat(),
                      "scenarios": list(r.result.get("scenarios", {})),
                      "compare": f"{base}/scenarios/{r.id}/compare",
                      "map": f"{base}/scenarios/{r.id}/map.geojson"}
                     for r in db.scalars(select(AnalysisResult).where(
                         AnalysisResult.project_id == pid,
                         AnalysisResult.kind == "hydro_scenarios")
                         .order_by(AnalysisResult.created_at.desc()))]
    for h in db.scalars(select(HydraulicImport).where(HydraulicImport.project_id == pid)):
        if candidate_id and h.candidate_site_id not in ids:
            continue
        timeline.append(_ev(h.imported_at, "specialist_import",
                            f"Specialist result imported: {h.software} – {h.scenario_name}",
                            import_id=str(h.id), status=h.status))
    versions = [{"version": v.version, "label": v.label, "created_at": v.created_at.isoformat(),
                 "checksum_sha256": v.checksum_sha256}
                for v in db.scalars(select(ProjectVersion).where(
                    ProjectVersion.project_id == pid).order_by(ProjectVersion.version))]
    for v in versions:
        timeline.append({"at": v["created_at"], "kind": "project_version",
                         "title": f"Project version {v['version']}: {v['label']}"})
    existing = [{"id": str(s.id), "name": s.name, "structure_type": s.structure_type,
                 "lifecycle": s.lifecycle, "capacity_m3": s.capacity_m3}
                for s in db.scalars(select(Structure).where(Structure.project_id == pid))]
    timeline.sort(key=lambda e: e["at"] or "")
    return {"project": {"id": str(pid), "code": ctx.project.code, "name": ctx.project.name},
            "sites": sites, "scenario_runs": scenario_runs, "project_versions": versions,
            "structures": existing, "layers": LAYERS, "timeline": timeline,
            "notice": NOTICE}


class MeasureIn(BaseModel):
    points: list[tuple[float, float]] = Field(min_length=2, max_length=200,
                                              description="[lon, lat] pairs")
    closed: bool = False
    dem_version_id: uuid.UUID | None = None
    profile_samples: int = Field(default=0, ge=0, le=500)


@router.post("/measure")
def measure(body: MeasureIn, ctx: Reader, db: DB, settings: Config):
    """Geodesic lengths (WGS84), enclosed area, and DEM elevations/profile if a DEM is given."""
    g = Geod(ellps="WGS84")
    lons, lats = zip(*body.points, strict=False)
    segs = [g.inv(lons[i], lats[i], lons[i + 1], lats[i + 1])[2]
            for i in range(len(lons) - 1)]
    out: dict[str, Any] = {"segments_m": [round(s, 2) for s in segs],
                           "length_m": round(sum(segs), 2), "method": "geodesic on WGS84"}
    if body.closed:
        if len(body.points) < 3:
            raise ValidationAppError("An area needs at least 3 points")
        area, perim = g.polygon_area_perimeter(lons, lats)
        out.update(area_m2=round(abs(area), 2), perimeter_m=round(perim, 2))
    if body.dem_version_id:
        dv = db.get(DatasetVersion, body.dem_version_id)
        if dv is None or dv.dataset.project_id not in (ctx.project.id, None):
            raise NotFoundError("DEM version not found")
        dem = Grid(ObjectStore(settings.storage_dir).resolve(dv.storage_uri))
        to_m = fp.to_m(dem.crs)
        pts = [to_m(Point(x, y)) for x, y in body.points]
        out["elevations_m"] = [_r(dem.at(p.x, p.y)) for p in pts]
        out["dem"] = {"version_id": str(dv.id), "resolution_m": dem.res,
                      "is_demo": dv.dataset.is_demo}
        if body.profile_samples:
            line = LineString([(p.x, p.y) for p in pts])
            out["profile"] = [{"distance_m": round(line.length * i / (body.profile_samples - 1),
                                                   2),
                               "elevation_m": _r(dem.at(*line.interpolate(
                                   line.length * i / (body.profile_samples - 1)).coords[0]))}
                              for i in range(body.profile_samples)] \
                if body.profile_samples > 1 else []
    return out


def _r(v: float) -> float | None:
    return None if v != v else round(v, 3)  # NaN → None
