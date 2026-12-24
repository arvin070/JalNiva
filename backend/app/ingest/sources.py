"""Source adapters.

Modes
- api: automated retrieval from a documented, publicly accessible endpoint.
- search: catalogue search only; files must be obtained by an authorised user.
- authorized_url: downloads a URL the user supplies, only from hosts the operator has
  allow-listed for that provider (AUTHORIZED_DOWNLOAD_HOSTS). No portal login, scraping
  or access control is bypassed; restricted portals stay restricted.
- Every adapter can also stamp provenance on manual uploads (source=<adapter id>).

Endpoints used (all documented by their providers):
- Copernicus DEM GLO-30 COGs on the AWS Open Data registry (copernicus-dem-30m bucket).
- NASA POWER daily point API (power.larc.nasa.gov/api/temporal/daily/point).
- OpenStreetMap Overpass API (overpass-api.de/api/interpreter).
- Copernicus Data Space Ecosystem OData catalogue (catalogue.dataspace.copernicus.eu).
"""

import csv
import json
import math
import tempfile
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import httpx
import rasterio
from rasterio.merge import merge

from app.core.config import Settings
from app.core.exceptions import ValidationAppError
from app.ingest.formats import DataKind, FileFormat
from app.ingest.http import SourceUnavailableError, check_public_https, fetch


@dataclass
class Product:
    id: str
    name: str
    kind: DataKind
    file_format: FileFormat
    description: str
    units: str | None = None
    params: dict[str, str] = field(default_factory=dict)


@dataclass
class FetchedFile:
    path: Path
    file_name: str
    source_urls: list[str]
    metadata: dict[str, Any] = field(default_factory=dict)
    quality_flags: list[str] = field(default_factory=list)
    cache_hits: int = 0


@dataclass
class FetchContext:
    client: httpx.Client
    cache_dir: Path
    work_dir: Path
    settings: Settings
    bbox: tuple[float, float, float, float]


class SourceAdapter:
    id: str = ""
    name: str = ""
    provider: str = ""
    homepage: str = ""
    mode: str = "api"
    license: str | None = None
    attribution: str | None = None
    terms_note: str = ""
    products: list[Product] = []

    def status(self, settings: Settings) -> dict[str, Any]:
        return {"available": True, "state": "ready"}

    def product(self, product_id: str) -> Product:
        for p in self.products:
            if p.id == product_id:
                return p
        raise ValidationAppError(f"{self.id} has no product '{product_id}'",
                                 details={"products": [p.id for p in self.products]})

    def fetch(self, product_id: str, params: dict[str, Any], ctx: FetchContext
              ) -> FetchedFile:
        raise ValidationAppError(f"{self.name} does not support automated download")

    def describe(self, settings: Settings) -> dict[str, Any]:
        return {
            "id": self.id, "name": self.name, "provider": self.provider,
            "homepage": self.homepage, "mode": self.mode, "license": self.license,
            "attribution": self.attribution, "terms_note": self.terms_note,
            "status": self.status(settings),
            "products": [{"id": p.id, "name": p.name, "kind": p.kind.value,
                          "file_format": p.file_format.value, "description": p.description,
                          "units": p.units, "params": p.params} for p in self.products],
        }


# ---- Copernicus DEM GLO-30 (public COGs) -------------------------------------------------


class CopernicusDEM(SourceAdapter):
    id = "copernicus_dem"
    name = "Copernicus DEM GLO-30"
    provider = "European Space Agency / Copernicus (AWS Open Data registry)"
    homepage = "https://registry.opendata.aws/copernicus-dem/"
    license = "Copernicus DEM licence (free use with attribution)"
    attribution = ("Copernicus DEM © DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH "
                   "2014-2018, provided under COPERNICUS by the European Union and ESA")
    terms_note = "Heights are metres above the EGM2008 geoid. ~30 m (1 arc-second) grid."
    products = [Product("glo30", "GLO-30 DSM", DataKind.DEM, FileFormat.GEOTIFF,
                        "1 arc-second digital surface model, mosaicked and clipped to the "
                        "request extent", units="m")]
    BASE = "https://copernicus-dem-30m.s3.amazonaws.com"

    @staticmethod
    def tile_name(lat: int, lon: int) -> str:
        ns, ew = ("N" if lat >= 0 else "S"), ("E" if lon >= 0 else "W")
        return f"Copernicus_DSM_COG_10_{ns}{abs(lat):02d}_00_{ew}{abs(lon):03d}_00_DEM"

    def tiles_for(self, bbox) -> list[str]:
        minx, miny, maxx, maxy = bbox
        # Tiles are named by their south-west corner; a max edge on a whole degree
        # doesn't need the next tile.
        lats = range(math.floor(miny), math.ceil(maxy))
        lons = range(math.floor(minx), math.ceil(maxx))
        return [self.tile_name(la, lo) for la in lats for lo in lons]

    def fetch(self, product_id, params, ctx):
        self.product(product_id)
        tiles = self.tiles_for(ctx.bbox)
        if len(tiles) > 16:
            raise ValidationAppError("Request extent needs more than 16 DEM tiles")
        paths, urls, hits, missing = [], [], 0, []
        for t in tiles:
            url = f"{self.BASE}/{t}/{t}.tif"
            got = fetch(ctx.client, ctx.cache_dir, "GET", url, ttl_s=30 * 86400, allow_404=True)
            if got is None:  # tiles over open ocean do not exist
                missing.append(t)
                continue
            paths.append(got.path)
            urls.append(url)
            hits += got.cache_hit
        if not paths:
            raise SourceUnavailableError("No Copernicus DEM tiles cover the request extent")
        out = ctx.work_dir / "copernicus_glo30_clip.tif"
        sources = [rasterio.open(p) for p in paths]
        try:
            mosaic, transform = merge(sources, bounds=ctx.bbox)
            profile = sources[0].profile | {
                "driver": "GTiff", "height": mosaic.shape[1], "width": mosaic.shape[2],
                "transform": transform, "compress": "deflate", "tiled": True,
                "blockxsize": 512, "blockysize": 512,
            }
            with rasterio.open(out, "w", **profile) as dst:
                dst.write(mosaic)
                dst.update_tags(SOURCE="Copernicus DEM GLO-30", VERTICAL_DATUM="EGM2008")
                dst.set_band_unit(1, "m")
        finally:
            for s in sources:
                s.close()
        return FetchedFile(out, out.name, urls, cache_hits=hits,
                           metadata={"tiles": tiles, "missing_tiles": missing,
                                     "vertical_datum": "EGM2008",
                                     "processing": "rasterio.merge mosaic clipped to bbox"})


# ---- NASA POWER (public daily point API) ------------------------------------------------


class NasaPower(SourceAdapter):
    id = "nasa_power"
    name = "NASA POWER daily precipitation"
    provider = "NASA Langley Research Center, POWER Project"
    homepage = "https://power.larc.nasa.gov/"
    license = "Public; cite the NASA POWER Project"
    attribution = ("These data were obtained from the NASA Langley Research Center (LaRC) "
                   "POWER Project funded through the NASA Earth Science/Applied Science Program")
    terms_note = ("Modelled/satellite-derived values on a ~0.5° grid, not rain-gauge "
                  "observations. Use IMD or state gauge records where available.")
    products = [Product(
        "precip_daily", "Daily corrected precipitation (PRECTOTCORR)", DataKind.RAINFALL,
        FileFormat.CSV, "Daily totals for one or more points", units="mm/day",
        params={"start": "YYYY-MM-DD", "end": "YYYY-MM-DD",
                "points": "list of [lon, lat] (max 10); default: centre of the extent"})]
    URL = "https://power.larc.nasa.gov/api/temporal/daily/point"
    FILL = -999.0

    @staticmethod
    def parse_csv(text: str) -> list[tuple[date, float | None]]:
        lines = text.splitlines()
        if "-END HEADER-" in lines:
            lines = lines[lines.index("-END HEADER-") + 1:]
        reader = csv.DictReader(lines)
        out = []
        for row in reader:
            if "DOY" in row:
                d = date(int(row["YEAR"]), 1, 1) + timedelta(days=int(row["DOY"]) - 1)
            else:
                d = date(int(row["YEAR"]), int(row["MO"]), int(row["DY"]))
            v = float(row["PRECTOTCORR"])
            out.append((d, None if v == NasaPower.FILL else v))
        return out

    def fetch(self, product_id, params, ctx):
        self.product(product_id)
        try:
            start = date.fromisoformat(params["start"])
            end = date.fromisoformat(params["end"])
        except (KeyError, ValueError) as exc:
            raise ValidationAppError("start and end (YYYY-MM-DD) are required") from exc
        if end < start or (end - start).days > 366 * 20:
            raise ValidationAppError("Date range must be ordered and at most 20 years")
        minx, miny, maxx, maxy = ctx.bbox
        points = params.get("points") or [[round((minx + maxx) / 2, 4),
                                           round((miny + maxy) / 2, 4)]]
        if len(points) > 10:
            raise ValidationAppError("At most 10 points per request")

        out = ctx.work_dir / "nasa_power_precip.csv"
        urls, hits, missing = [], 0, 0
        with open(out, "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["date", "lon", "lat", "rainfall_mm"])
            for lon, lat in points:
                q = {"parameters": "PRECTOTCORR", "community": "AG", "longitude": lon,
                     "latitude": lat, "start": start.strftime("%Y%m%d"),
                     "end": end.strftime("%Y%m%d"), "format": "CSV"}
                got = fetch(ctx.client, ctx.cache_dir, "GET", self.URL, params=q)
                hits += got.cache_hit
                urls.append(str(httpx.URL(self.URL, params=q)))
                for d, v in self.parse_csv(got.path.read_text()):
                    if v is None:
                        missing += 1
                        continue
                    w.writerow([d.isoformat(), lon, lat, v])
        flags = [f"fill_values_dropped:{missing}"] if missing else []
        return FetchedFile(out, out.name, urls, cache_hits=hits, quality_flags=flags,
                           metadata={"parameter": "PRECTOTCORR", "temporal": "daily",
                                     "points": points, "data_nature": "modelled"})


# ---- OpenStreetMap Overpass (public) ----------------------------------------------------


class OsmOverpass(SourceAdapter):
    id = "osm_overpass"
    name = "OpenStreetMap waterways (Overpass API)"
    provider = "OpenStreetMap contributors via the Overpass API"
    homepage = "https://wiki.openstreetmap.org/wiki/Overpass_API"
    license = "Open Database License (ODbL) 1.0"
    attribution = "© OpenStreetMap contributors"
    terms_note = ("Volunteered data; completeness varies. Respect the public instance's "
                  "usage policy: few, small requests.")
    products = [Product("waterways", "Waterways", DataKind.DRAINAGE, FileFormat.GEOJSON,
                        "Rivers, streams, canals and drains as LineStrings")]
    URL = "https://overpass-api.de/api/interpreter"
    TYPES = ("river", "stream", "canal", "drain", "ditch")

    def query(self, bbox) -> str:
        minx, miny, maxx, maxy = bbox
        types = "|".join(self.TYPES)
        return (f'[out:json][timeout:120];(way["waterway"~"^({types})$"]'
                f"({miny},{minx},{maxy},{maxx}););out geom;")

    @staticmethod
    def to_geojson(payload: dict) -> dict:
        features = []
        for el in payload.get("elements", []):
            coords = [[p["lon"], p["lat"]] for p in el.get("geometry") or []]
            if el.get("type") != "way" or len(coords) < 2:
                continue
            tags = el.get("tags", {})
            features.append({"type": "Feature",
                             "geometry": {"type": "LineString", "coordinates": coords},
                             "properties": {"osm_id": el["id"], "waterway": tags.get("waterway"),
                                            "name": tags.get("name"),
                                            "intermittent": tags.get("intermittent")}})
        return {"type": "FeatureCollection", "features": features}

    def fetch(self, product_id, params, ctx):
        self.product(product_id)
        minx, miny, maxx, maxy = ctx.bbox
        if (maxx - minx) * (maxy - miny) > 1.0:
            raise ValidationAppError("Overpass requests are limited to about 1 square degree")
        got = fetch(ctx.client, ctx.cache_dir, "POST", self.URL,
                    data={"data": self.query(ctx.bbox)}, ttl_s=7 * 86400)
        try:
            payload = json.loads(got.path.read_text())
        except json.JSONDecodeError as exc:
            raise SourceUnavailableError("Overpass returned a non-JSON response") from exc
        fc = self.to_geojson(payload)
        out = ctx.work_dir / "osm_waterways.geojson"
        out.write_text(json.dumps(fc))
        return FetchedFile(out, out.name, [self.URL], cache_hits=int(got.cache_hit),
                           metadata={"overpass_query": self.query(ctx.bbox),
                                     "osm_base": payload.get("osm3s", {}).get("timestamp_osm_base"),
                                     "feature_count": len(fc["features"])})


# ---- Copernicus Data Space catalogue (search only) --------------------------------------


class CopernicusDataSpace(SourceAdapter):
    id = "copernicus_dataspace"
    name = "Copernicus Data Space Ecosystem (Sentinel-2 catalogue)"
    provider = "European Commission / ESA, Copernicus Data Space Ecosystem"
    homepage = "https://dataspace.copernicus.eu/"
    mode = "search"
    license = "Copernicus Sentinel data legal notice (free, full and open)"
    attribution = "Contains modified Copernicus Sentinel data [year]"
    terms_note = ("Catalogue search is public. Product download needs a registered CDSE "
                  "account, and products arrive as SAFE archives which this module does not "
                  "process: export a GeoTIFF (e.g. from Copernicus Browser) and upload it.")
    products = [Product("sentinel2_search", "Sentinel-2 product search",
                        DataKind.SATELLITE_IMAGERY, FileFormat.GEOTIFF,
                        "Lists Sentinel-2 products over the extent (metadata only)",
                        params={"start": "YYYY-MM-DD", "end": "YYYY-MM-DD",
                                "max_cloud_pct": "0-100 (default 30)", "limit": "1-50"})]
    URL = "https://catalogue.dataspace.copernicus.eu/odata/v1/Products"

    def search(self, client: httpx.Client, bbox, params: dict[str, Any]) -> list[dict]:
        minx, miny, maxx, maxy = bbox
        ring = f"{minx} {miny},{maxx} {miny},{maxx} {maxy},{minx} {maxy},{minx} {miny}"
        start = date.fromisoformat(params.get("start") or
                                   (date.today() - timedelta(days=90)).isoformat())
        end = date.fromisoformat(params.get("end") or date.today().isoformat())
        cloud = float(params.get("max_cloud_pct", 30))
        flt = (
            "Collection/Name eq 'SENTINEL-2' and "
            f"OData.CSC.Intersects(area=geography'SRID=4326;POLYGON(({ring}))') and "
            f"ContentDate/Start gt {start.isoformat()}T00:00:00.000Z and "
            f"ContentDate/Start lt {end.isoformat()}T23:59:59.999Z and "
            "Attributes/OData.CSC.DoubleAttribute/any(att:att/Name eq 'cloudCover' and "
            f"att/OData.CSC.DoubleAttribute/Value le {cloud:.2f})"
        )
        q = {"$filter": flt, "$orderby": "ContentDate/Start desc",
             "$top": max(1, min(int(params.get("limit", 20)), 50))}
        try:
            r = client.get(self.URL, params=q)
        except httpx.HTTPError as exc:
            raise SourceUnavailableError(f"CDSE catalogue request failed: {exc}") from exc
        if r.status_code >= 400:
            raise SourceUnavailableError(f"CDSE catalogue answered HTTP {r.status_code}",
                                         details={"body": r.text[:500]})
        return [{"id": p.get("Id"), "name": p.get("Name"),
                 "sensing_start": (p.get("ContentDate") or {}).get("Start"),
                 "online": p.get("Online"), "size_bytes": p.get("ContentLength")}
                for p in r.json().get("value", [])]


# ---- Restricted national portals: authorised URLs only ---------------------------------


class AuthorizedPortal(SourceAdapter):
    mode = "authorized_url"
    accepted: tuple[tuple[DataKind, FileFormat], ...] = ()
    terms_note = ("Data from this portal is obtained by an authorised, registered user. "
                  "Either upload the file you downloaded, or have the operator allow-list "
                  "the portal's download host and pass the direct file URL.")

    def __init__(self) -> None:
        self.products = [
            Product(f"{k.value}_{f.value}", f"{k.value} ({f.value})", k, f,
                    "Direct file URL from an authorised session",
                    params={"url": "https URL on an allow-listed host"})
            for k, f in self.accepted
        ]

    def allowed_hosts(self, settings: Settings) -> set[str]:
        return {h.split(":", 1)[1].strip().lower()
                for h in settings.authorized_download_hosts.split(",")
                if h.strip().startswith(f"{self.id}:")}

    def status(self, settings):
        hosts = self.allowed_hosts(settings)
        if not hosts:
            return {"available": False, "state": "upload_only",
                    "detail": f"Set AUTHORIZED_DOWNLOAD_HOSTS={self.id}:<host> to enable URL "
                              "downloads; uploads work without configuration."}
        return {"available": True, "state": "ready", "hosts": sorted(hosts)}

    def fetch(self, product_id, params, ctx):
        product = self.product(product_id)
        url = params.get("url") or ""
        check_public_https(url, self.allowed_hosts(ctx.settings))
        got = fetch(ctx.client, ctx.cache_dir, "GET", url, ttl_s=86400)
        final_host = httpx.URL(got.url).host
        check_public_https(f"https://{final_host}/", self.allowed_hosts(ctx.settings))
        suffix = {FileFormat.SHP_ZIP: ".zip", FileFormat.GEOTIFF: ".tif",
                  FileFormat.NETCDF: ".nc", FileFormat.GEOJSON: ".geojson",
                  FileFormat.KML: ".kml", FileFormat.CSV: ".csv"}[product.file_format]
        name = Path(httpx.URL(got.url).path).name or f"{self.id}{suffix}"
        if not name.lower().endswith(suffix):
            name += suffix
        return FetchedFile(got.path, name, [got.url], cache_hits=int(got.cache_hit))


class Bhuvan(AuthorizedPortal):
    id = "isro_bhuvan"
    name = "ISRO Bhuvan"
    provider = "National Remote Sensing Centre (NRSC), ISRO"
    homepage = "https://bhuvan.nrsc.gov.in/"
    license = "As per Bhuvan terms of use for the specific product"
    accepted = ((DataKind.LAND_USE_LAND_COVER, FileFormat.GEOTIFF),
                (DataKind.LAND_USE_LAND_COVER, FileFormat.SHP_ZIP),
                (DataKind.SATELLITE_IMAGERY, FileFormat.GEOTIFF),
                (DataKind.DEM, FileFormat.GEOTIFF),
                (DataKind.SOIL, FileFormat.SHP_ZIP),
                (DataKind.DRAINAGE, FileFormat.SHP_ZIP),
                (DataKind.ADMINISTRATIVE_BOUNDARY, FileFormat.SHP_ZIP))


class IndiaWris(AuthorizedPortal):
    id = "india_wris"
    name = "India-WRIS"
    provider = "Ministry of Jal Shakti, Government of India"
    homepage = "https://indiawris.gov.in/"
    license = "As per India-WRIS terms of use"
    accepted = ((DataKind.RAINFALL, FileFormat.CSV), (DataKind.GROUNDWATER, FileFormat.CSV),
                (DataKind.DRAINAGE, FileFormat.SHP_ZIP),
                (DataKind.DRAINAGE, FileFormat.GEOJSON))


class Cgwb(AuthorizedPortal):
    id = "cgwb"
    name = "Central Ground Water Board"
    provider = "Central Ground Water Board, Ministry of Jal Shakti"
    homepage = "https://cgwb.gov.in/"
    license = "As per CGWB data-sharing terms"
    accepted = ((DataKind.GROUNDWATER, FileFormat.CSV),
                (DataKind.GROUNDWATER, FileFormat.SHP_ZIP))


ADAPTERS: dict[str, SourceAdapter] = {
    a.id: a for a in (CopernicusDEM(), NasaPower(), OsmOverpass(), CopernicusDataSpace(),
                      Bhuvan(), IndiaWris(), Cgwb())
}


def get_adapter(adapter_id: str) -> SourceAdapter:
    adapter = ADAPTERS.get(adapter_id)
    if adapter is None:
        raise ValidationAppError(f"Unknown source '{adapter_id}'",
                                 details={"sources": sorted(ADAPTERS)})
    return adapter


def new_work_dir(root: Path) -> Path:
    return Path(tempfile.mkdtemp(dir=root / "tmp"))

