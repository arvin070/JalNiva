"""Supported formats, data kinds, and format detection."""

from enum import StrEnum
from pathlib import Path

from app.core.exceptions import ValidationAppError


class FileFormat(StrEnum):
    GEOTIFF = "geotiff"
    NETCDF = "netcdf"
    SHP_ZIP = "shp_zip"
    GEOJSON = "geojson"
    KML = "kml"
    CSV = "csv"


class DataKind(StrEnum):
    DEM = "dem"
    SATELLITE_IMAGERY = "satellite_imagery"
    RAINFALL = "rainfall"
    SOIL = "soil"
    GROUNDWATER = "groundwater"
    LAND_USE_LAND_COVER = "lulc"
    DRAINAGE = "drainage"
    ADMINISTRATIVE_BOUNDARY = "administrative_boundary"
    CADASTRAL = "cadastral"
    # M10
    GEOLOGY = "geology"
    INFILTRATION = "infiltration"
    # M15
    HAZARD = "hazard"
    # M16
    ENVIRONMENTAL = "environmental"


F, K = FileFormat, DataKind
VECTOR = {F.SHP_ZIP, F.GEOJSON, F.KML}

ALLOWED_FORMATS: dict[DataKind, frozenset[FileFormat]] = {
    K.DEM: frozenset({F.GEOTIFF, F.NETCDF}),
    K.SATELLITE_IMAGERY: frozenset({F.GEOTIFF}),
    K.RAINFALL: frozenset({F.CSV, F.NETCDF}),
    K.SOIL: frozenset({F.GEOTIFF, *VECTOR}),
    K.GROUNDWATER: frozenset({F.CSV, F.GEOJSON, F.SHP_ZIP}),
    K.LAND_USE_LAND_COVER: frozenset({F.GEOTIFF, *VECTOR}),
    K.DRAINAGE: frozenset(VECTOR),
    K.ADMINISTRATIVE_BOUNDARY: frozenset(VECTOR),
    K.CADASTRAL: frozenset(VECTOR),
    K.GEOLOGY: frozenset(VECTOR),
    K.INFILTRATION: frozenset({F.CSV}),
    K.HAZARD: frozenset(VECTOR),
    K.ENVIRONMENTAL: frozenset(VECTOR),
}

# Kinds that are always stored as restricted (visible to non-field project roles only).
RESTRICTED_KINDS = frozenset({K.CADASTRAL})

DEFAULT_UNITS: dict[DataKind, str] = {
    K.DEM: "m",
    K.RAINFALL: "mm",
    K.GROUNDWATER: "m below ground level",
    K.INFILTRATION: "mm/h",
}

_EXTENSIONS = {
    ".tif": F.GEOTIFF, ".tiff": F.GEOTIFF, ".nc": F.NETCDF, ".nc4": F.NETCDF,
    ".zip": F.SHP_ZIP, ".geojson": F.GEOJSON, ".json": F.GEOJSON, ".kml": F.KML,
    ".csv": F.CSV,
}


def detect_format(path: Path, file_name: str) -> FileFormat:
    """Detect from magic bytes, cross-checked with the extension."""
    with open(path, "rb") as fh:
        head = fh.read(512)
    by_ext = _EXTENSIONS.get(Path(file_name).suffix.lower())

    if head[:4] in (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"):
        sniffed = F.GEOTIFF
    elif head[:4] in (b"CDF\x01", b"CDF\x02", b"CDF\x05") or head[:8] == b"\x89HDF\r\n\x1a\n":
        sniffed = F.NETCDF
    elif head[:4] == b"PK\x03\x04":
        sniffed = F.SHP_ZIP
    else:
        text = head.decode("utf-8", errors="ignore").lstrip("\ufeff \t\r\n").lower()
        if text.startswith("<?xml") or text.startswith("<kml"):
            sniffed = F.KML if "<kml" in text or by_ext == F.KML else None
        elif text.startswith("{"):
            sniffed = F.GEOJSON
        elif by_ext == F.CSV:
            sniffed = F.CSV
        else:
            sniffed = None

    if sniffed is None:
        raise ValidationAppError(
            "Unrecognised file format",
            details={"supported": [f.value for f in FileFormat]},
        )
    if by_ext is not None and by_ext != sniffed:
        raise ValidationAppError(
            f"File content is {sniffed.value} but the extension suggests {by_ext.value}")
    return sniffed


def check_allowed(kind: DataKind, fmt: FileFormat) -> None:
    if fmt not in ALLOWED_FORMATS[kind]:
        raise ValidationAppError(
            f"{fmt.value} is not accepted for {kind.value}",
            details={"accepted": sorted(f.value for f in ALLOWED_FORMATS[kind])},
        )
