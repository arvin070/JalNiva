"""M04 file formats, inspection, storage and source adapters (no database, no network)."""

import io
import zipfile
from pathlib import Path

import httpx
import pytest

from app.core.config import Settings
from app.core.exceptions import ValidationAppError
from app.ingest import synthetic
from app.ingest.formats import DataKind, FileFormat, check_allowed, detect_format
from app.ingest.http import check_public_https, fetch
from app.ingest.inspect import inspect_file
from app.ingest.sources import ADAPTERS, CopernicusDEM, NasaPower, OsmOverpass
from app.ingest.storage import ObjectStore, safe_filename


@pytest.fixture(scope="module")
def fx(tmp_path_factory) -> dict[str, Path]:
    folder = tmp_path_factory.mktemp("synthetic")
    return {p.name: p for p in synthetic.write_all(folder)}


@pytest.mark.parametrize(("name", "fmt"), [
    ("synthetic_dem.tif", FileFormat.GEOTIFF),
    ("synthetic_rainfall_grid.nc", FileFormat.NETCDF),
    ("synthetic_admin_units_shp.zip", FileFormat.SHP_ZIP),
    ("synthetic_drainage.geojson", FileFormat.GEOJSON),
    ("synthetic_drainage.kml", FileFormat.KML),
    ("synthetic_rainfall.csv", FileFormat.CSV),
])
def test_detect_all_supported_formats(fx, name, fmt):
    assert detect_format(fx[name], name) == fmt


def test_extension_must_match_content(fx):
    with pytest.raises(ValidationAppError, match="content is geotiff"):
        detect_format(fx["synthetic_dem.tif"], "renamed.csv")


def test_kind_format_matrix():
    check_allowed(DataKind.DEM, FileFormat.GEOTIFF)
    with pytest.raises(ValidationAppError):
        check_allowed(DataKind.DEM, FileFormat.CSV)
    with pytest.raises(ValidationAppError):
        check_allowed(DataKind.CADASTRAL, FileFormat.GEOTIFF)


def test_dem_inspection(fx):
    i = inspect_file(fx["synthetic_dem.tif"], FileFormat.GEOTIFF, DataKind.DEM)
    assert i.source_crs == "EPSG:4326" and i.units == "m"
    assert 30 < i.resolution_m < 31.5  # 1 arc-second measured in UTM 43N
    assert i.metadata["band1_stats"]["max"] <= 100.0
    assert 99 < i.completeness_pct < 100  # one nodata pixel


def test_netcdf_units_come_from_data_variable(fx):
    i = inspect_file(fx["synthetic_rainfall_grid.nc"], FileFormat.NETCDF, DataKind.RAINFALL)
    assert i.units == "mm" and i.bounds_4326 is not None


def test_projected_shapefile_reprojected_to_wgs84(fx):
    i = inspect_file(fx["synthetic_admin_units_shp.zip"], FileFormat.SHP_ZIP,
                     DataKind.ADMINISTRATIVE_BOUNDARY)
    assert i.source_crs == "EPSG:32643" and i.feature_count == 2
    minx, miny, maxx, maxy = i.bounds_4326
    assert 77.39 < minx < maxx < 77.45 and 8.17 < miny < maxy < 8.21


def test_shapefile_zip_validation(tmp_path):
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr("only.shp", b"x")
    with pytest.raises(ValidationAppError, match="missing"):
        inspect_file(bad, FileFormat.SHP_ZIP, DataKind.SOIL)
    evil = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil, "w") as zf:
        zf.writestr("../x.shp", b"x")
    with pytest.raises(ValidationAppError, match="unsafe"):
        inspect_file(evil, FileFormat.SHP_ZIP, DataKind.SOIL)


def test_csv_observations(fx):
    r = inspect_file(fx["synthetic_rainfall.csv"], FileFormat.CSV, DataKind.RAINFALL)
    assert r.feature_count == 10 and str(r.period_start) == "2024-10-01"
    assert r.metadata["mapping"]["value"] == "rainfall_mm"
    g = inspect_file(fx["synthetic_groundwater.csv"], FileFormat.CSV, DataKind.GROUNDWATER)
    assert "invalid_values:1" in g.quality_flags and g.completeness_pct == 75.0
    assert g.metadata["distinct_locations"] == 2


def test_csv_without_measurement_column_needs_mapping(tmp_path):
    p = tmp_path / "x.csv"
    p.write_text("date,lon,lat,rain\n2024-01-01,77.4,8.2,3\n")
    with pytest.raises(ValidationAppError, match="measurement column"):
        inspect_file(p, FileFormat.CSV, DataKind.RAINFALL)
    ok = inspect_file(p, FileFormat.CSV, DataKind.RAINFALL, {"csv_mapping": {"value": "rain"}})
    assert ok.metadata["mapping"]["value"] == "rain"


def test_object_store_dedupes_and_limits(tmp_path):
    store = ObjectStore(tmp_path)
    a = store.put_stream(io.BytesIO(b"abc"), "a.csv", 100)
    b = store.put_stream(io.BytesIO(b"abc"), "other-name.csv", 100)
    assert a.sha256 == b.sha256 and a.path == b.path
    with pytest.raises(ValidationAppError, match="limit"):
        store.put_stream(io.BytesIO(b"x" * 200), "big.csv", 100)
    with pytest.raises(ValidationAppError):
        store.resolve("../../etc/passwd")
    assert safe_filename("../../etc/pass wd") == "pass_wd"


def test_copernicus_tile_names_for_kanniyakumari():
    dem = CopernicusDEM()
    assert dem.tiles_for((77.05, 8.0, 77.65, 8.65)) == [
        "Copernicus_DSM_COG_10_N08_00_E077_00_DEM"]
    assert dem.tile_name(-1, -60) == "Copernicus_DSM_COG_10_S01_00_W060_00_DEM"


def test_nasa_power_csv_parsing():
    text = ("-BEGIN HEADER-\nNASA/POWER ...\n-END HEADER-\nYEAR,MO,DY,PRECTOTCORR\n"
            "2024,10,1,12.5\n2024,10,2,-999\n")
    rows = NasaPower.parse_csv(text)
    assert rows[0][1] == 12.5 and rows[1][1] is None


def test_osm_overpass_to_geojson():
    fc = OsmOverpass.to_geojson({"elements": [
        {"type": "way", "id": 1, "tags": {"waterway": "stream", "name": "S"},
         "geometry": [{"lat": 8.1, "lon": 77.4}, {"lat": 8.2, "lon": 77.5}]},
        {"type": "way", "id": 2, "geometry": [{"lat": 8.1, "lon": 77.4}]},
    ]})
    assert len(fc["features"]) == 1
    assert fc["features"][0]["geometry"]["coordinates"][0] == [77.4, 8.1]


def test_http_cache(tmp_path):
    calls = []

    def handler(request):
        calls.append(request.url)
        return httpx.Response(200, content=b"payload")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    a = fetch(client, tmp_path, "GET", "https://example.com/x")
    b = fetch(client, tmp_path, "GET", "https://example.com/x")
    assert not a.cache_hit and b.cache_hit and len(calls) == 1
    assert b.path.read_bytes() == b"payload"


def test_authorized_url_guard():
    with pytest.raises(ValidationAppError, match="https"):
        check_public_https("http://example.com/f.zip", {"example.com"})
    with pytest.raises(ValidationAppError, match="authorised host"):
        check_public_https("https://evil.example.org/f.zip", {"example.com"})


def test_restricted_portals_are_upload_only_until_configured():
    s = Settings(_env_file=None)
    for key in ("isro_bhuvan", "india_wris", "cgwb"):
        assert ADAPTERS[key].status(s)["state"] == "upload_only"
    s2 = Settings(_env_file=None, authorized_download_hosts="cgwb:cgwb.gov.in")
    assert ADAPTERS["cgwb"].status(s2)["hosts"] == ["cgwb.gov.in"]
    assert ADAPTERS["isro_bhuvan"].status(s2)["available"] is False
