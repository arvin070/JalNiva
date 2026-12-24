"""GeoJSON geometry validation and conversion (deterministic, no database needed).

Interchange CRS is EPSG:4326 (lon, lat order, as GeoJSON requires). Coordinates are
forced to 2D; elevation is stored in attribute columns, never in geometry.
"""

from typing import Any

import shapely
from geoalchemy2.elements import WKBElement
from geoalchemy2.shape import from_shape, to_shape
from shapely.geometry import MultiPolygon, Polygon, mapping, shape
from shapely.geometry.base import BaseGeometry
from shapely.validation import explain_validity

from app.core.exceptions import ValidationAppError

WGS84 = 4326
SUPPORTED_TYPES = ("Point", "LineString", "Polygon", "MultiPolygon")


def parse_geometry(
    geojson: dict[str, Any] | None, *, expected: str, repair: bool = False
) -> BaseGeometry:
    """Validate a GeoJSON geometry for a column of type `expected`.

    - Polygon is promoted to MultiPolygon for MultiPolygon columns.
    - Invalid geometry is rejected with the reason, or repaired with make_valid when
      `repair` is True (the repair is deterministic; callers record that it happened).
    """
    if expected not in SUPPORTED_TYPES:
        raise ValueError(f"unsupported column type {expected}")
    if not isinstance(geojson, dict) or "type" not in geojson:
        raise ValidationAppError("Geometry must be a GeoJSON geometry object")
    if geojson.get("type") not in SUPPORTED_TYPES:
        raise ValidationAppError(
            f"Geometry type {geojson.get('type')!r} is not supported",
            details={"supported": list(SUPPORTED_TYPES)},
        )
    try:
        geom = shapely.force_2d(shape(geojson))
    except Exception as exc:  # shapely raises several types for malformed input
        raise ValidationAppError("Malformed GeoJSON geometry", details=str(exc)) from exc

    if geom.is_empty:
        raise ValidationAppError("Geometry is empty")
    minx, miny, maxx, maxy = geom.bounds
    if minx < -180 or maxx > 180 or miny < -90 or maxy > 90:
        raise ValidationAppError(
            "Coordinates are outside EPSG:4326 bounds; send [longitude, latitude] in degrees",
            details={"bounds": [minx, miny, maxx, maxy]},
        )

    if not geom.is_valid:
        reason = explain_validity(geom)
        if not repair:
            raise ValidationAppError("Geometry is not valid", details={"reason": reason})
        geom = _repair(geom, expected)

    if expected == "MultiPolygon" and isinstance(geom, Polygon):
        geom = MultiPolygon([geom])
    if geom.geom_type != expected:
        raise ValidationAppError(
            f"Expected {expected} geometry, got {geom.geom_type}"
        )
    return geom


def _repair(geom: BaseGeometry, expected: str) -> BaseGeometry:
    fixed = shapely.make_valid(geom)
    if expected in ("Polygon", "MultiPolygon"):
        members = getattr(fixed, "geoms", [fixed])
        polys = [g for g in members if isinstance(g, Polygon | MultiPolygon)]
        parts = [p for g in polys for p in (g.geoms if isinstance(g, MultiPolygon) else [g])]
        if not parts:
            raise ValidationAppError("Geometry could not be repaired into a polygon")
        fixed = parts[0] if expected == "Polygon" and len(parts) == 1 else MultiPolygon(parts)
    return fixed


def to_db(geom: BaseGeometry | None) -> WKBElement | None:
    return from_shape(geom, srid=WGS84) if geom is not None else None


def to_geojson(value: Any) -> dict[str, Any] | None:
    """DB geometry (WKB element) or shapely geometry → GeoJSON dict."""
    if value is None:
        return None
    geom = to_shape(value) if isinstance(value, WKBElement) else value
    return mapping(geom)


def parse_bbox(bbox: str | None) -> tuple[float, float, float, float] | None:
    if not bbox:
        return None
    try:
        minx, miny, maxx, maxy = (float(v) for v in bbox.split(","))
    except ValueError as exc:
        raise ValidationAppError("bbox must be 'minLon,minLat,maxLon,maxLat'") from exc
    if not (-180 <= minx < maxx <= 180 and -90 <= miny < maxy <= 90):
        raise ValidationAppError("bbox is out of range or inverted")
    return minx, miny, maxx, maxy
