"""M03 geometry validation and metric CRS helpers (no database)."""

import pytest
from shapely.geometry import MultiPolygon

from app.core.exceptions import ValidationAppError
from app.geo.crs import area_m2, length_m, utm_epsg_for, validate_metric_epsg
from app.geo.geometry import parse_bbox, parse_geometry, to_geojson

# Synthetic test shapes near Nagercoil. Not real features.
SQUARE = {"type": "Polygon", "coordinates": [[
    [77.40, 8.17], [77.41, 8.17], [77.41, 8.18], [77.40, 8.18], [77.40, 8.17]]]}
BOWTIE = {"type": "Polygon", "coordinates": [[
    [77.40, 8.17], [77.41, 8.18], [77.41, 8.17], [77.40, 8.18], [77.40, 8.17]]]}


def test_polygon_promoted_to_multipolygon():
    geom = parse_geometry(SQUARE, expected="MultiPolygon")
    assert isinstance(geom, MultiPolygon)
    assert to_geojson(geom)["type"] == "MultiPolygon"


def test_type_mismatch_rejected():
    with pytest.raises(ValidationAppError, match="Expected Point"):
        parse_geometry(SQUARE, expected="Point")


def test_unsupported_and_malformed():
    with pytest.raises(ValidationAppError, match="not supported"):
        parse_geometry({"type": "GeometryCollection", "geometries": []}, expected="Point")
    with pytest.raises(ValidationAppError, match="Malformed"):
        parse_geometry({"type": "Point", "coordinates": "x"}, expected="Point")


def test_swapped_or_projected_coordinates_rejected():
    with pytest.raises(ValidationAppError, match="EPSG:4326"):
        parse_geometry({"type": "Point", "coordinates": [700000, 900000]}, expected="Point")


def test_invalid_polygon_rejected_with_reason_or_repaired():
    with pytest.raises(ValidationAppError) as err:
        parse_geometry(BOWTIE, expected="MultiPolygon")
    assert "Self-intersection" in err.value.details["reason"]
    fixed = parse_geometry(BOWTIE, expected="MultiPolygon", repair=True)
    assert fixed.is_valid and fixed.geom_type == "MultiPolygon" and len(fixed.geoms) == 2


def test_z_coordinates_dropped():
    geom = parse_geometry({"type": "Point", "coordinates": [77.4, 8.1, 35.0]}, expected="Point")
    assert not geom.has_z


def test_utm_zone_selection():
    assert utm_epsg_for(77.4, 8.18) == 32643  # Kanniyakumari, UTM 43N
    assert utm_epsg_for(-43.2, -22.9) == 32723  # southern hemisphere
    assert utm_epsg_for(180, 0) == 32660


def test_metric_crs_validation():
    assert validate_metric_epsg(32643) == 32643
    with pytest.raises(ValidationAppError, match="not a projected"):
        validate_metric_epsg(4326)


def test_area_and_length_in_metres():
    # 0.01° x 0.01° at 8.2°N: about 1.1 km x 1.1 km.
    a = area_m2(parse_geometry(SQUARE, expected="Polygon"))
    assert 1.20e6 < a < 1.24e6
    line = parse_geometry({"type": "LineString", "coordinates": [[77.40, 8.17], [77.40, 8.18]]},
                          expected="LineString")
    assert 1100 < length_m(line) < 1110  # 0.01° of latitude ≈ 1.106 km
    assert area_m2(parse_geometry(SQUARE, expected="Polygon")) == a  # deterministic


def test_bbox_parsing():
    assert parse_bbox("77.1,8.0,77.6,8.6") == (77.1, 8.0, 77.6, 8.6)
    assert parse_bbox(None) is None
    with pytest.raises(ValidationAppError):
        parse_bbox("77.6,8.0,77.1,8.6")
