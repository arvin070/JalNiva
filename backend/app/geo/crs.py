"""Projected CRS selection and metric measurements.

Areas and lengths are never computed in degrees. Geometries are projected to a UTM
zone (WGS 84 / UTM, EPSG:326xx north, 327xx south) before measuring. Kanniyakumari
(about 77.1–77.6°E) lies in UTM zone 43N, EPSG:32643, the project default.
"""

from functools import lru_cache

from pyproj import CRS, Transformer
from shapely.geometry.base import BaseGeometry
from shapely.ops import transform

from app.core.exceptions import ValidationAppError

DEFAULT_METRIC_EPSG = 32643  # WGS 84 / UTM zone 43N


def utm_epsg_for(lon: float, lat: float) -> int:
    if not (-180 <= lon <= 180 and -84 <= lat <= 84):
        raise ValidationAppError("UTM is defined between 84°S and 84°N")
    zone = min(int((lon + 180) // 6) + 1, 60)
    return (32600 if lat >= 0 else 32700) + zone


def validate_metric_epsg(epsg: int) -> int:
    try:
        crs = CRS.from_epsg(epsg)
    except Exception as exc:
        raise ValidationAppError(f"EPSG:{epsg} is not a known CRS") from exc
    if not crs.is_projected:
        raise ValidationAppError(f"EPSG:{epsg} is not a projected CRS")
    unit = crs.axis_info[0].unit_name
    if unit not in ("metre", "meter"):
        raise ValidationAppError(f"EPSG:{epsg} uses {unit}, not metres")
    return epsg


@lru_cache(maxsize=32)
def _to_metric(epsg: int) -> Transformer:
    return Transformer.from_crs(4326, epsg, always_xy=True)


def project(geom: BaseGeometry, epsg: int) -> BaseGeometry:
    return transform(_to_metric(epsg).transform, geom)


def area_m2(geom: BaseGeometry, epsg: int = DEFAULT_METRIC_EPSG) -> float:
    return round(project(geom, epsg).area, 2)


def length_m(geom: BaseGeometry, epsg: int = DEFAULT_METRIC_EPSG) -> float:
    return round(project(geom, epsg).length, 2)
