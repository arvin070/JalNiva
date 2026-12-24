"""Area-of-interest selection shared by processing modules."""

from typing import Any

from geoalchemy2.shape import to_shape
from shapely.geometry import box
from shapely.geometry.base import BaseGeometry
from sqlalchemy.orm import Session

from app.core.exceptions import NotFoundError, ValidationAppError
from app.geo.geometry import parse_bbox, parse_geometry
from app.ingest.study_area import STUDY_AREAS
from app.models.geo import AdministrativeBoundary, Watershed
from app.models.project import Project

AOI_TYPES = ("project", "bbox", "geometry", "boundary", "watershed", "study_area", "none")


def resolve_aoi(db: Session, project: Project, spec: dict[str, Any] | None
                ) -> tuple[BaseGeometry | None, dict[str, Any]]:
    """Returns (geometry in EPSG:4326 or None for the full extent, description)."""
    spec = spec or {"type": "project" if project.study_area is not None else "none"}
    kind = spec.get("type")
    if kind not in AOI_TYPES:
        raise ValidationAppError(f"Unknown AOI type '{kind}'", details={"types": AOI_TYPES})
    if kind == "none":
        return None, {"type": "none", "note": "full extent of the input"}
    if kind == "project":
        if project.study_area is None:
            raise ValidationAppError("The project has no study area; choose another AOI")
        return to_shape(project.study_area), {"type": "project", "project_id": str(project.id)}
    if kind == "bbox":
        b = spec.get("bbox") or []
        return box(*parse_bbox(",".join(map(str, b)))), {"type": "bbox", "bbox": b}
    if kind == "geometry":
        g = spec.get("geometry")
        gt = (g or {}).get("type")
        geom = parse_geometry(g, expected="MultiPolygon" if gt in ("Polygon", "MultiPolygon")
                              else "Polygon")
        return geom, {"type": "geometry"}
    if kind == "boundary":
        b = db.get(AdministrativeBoundary, spec.get("boundary_id"))
        if b is None:
            raise NotFoundError("Boundary not found")
        return to_shape(b.geom), {"type": "boundary", "boundary_id": str(b.id), "name": b.name,
                                  "level": b.level, "is_demo": b.is_demo}
    if kind == "watershed":
        w = db.get(Watershed, spec.get("watershed_id"))
        if w is None or w.project_id != project.id:
            raise NotFoundError("Watershed not found in this project")
        return to_shape(w.geom), {"type": "watershed", "watershed_id": str(w.id), "name": w.name}
    area = STUDY_AREAS.get(spec.get("key", "kanniyakumari"))
    if area is None:
        raise NotFoundError("Unknown study area")
    return box(*area.request_bbox), {"type": "study_area", "key": area.key,
                                     "is_boundary": False, "note": area.note}
