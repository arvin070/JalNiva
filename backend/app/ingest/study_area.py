"""Study areas used to bound data requests.

The envelope below is a request extent only, chosen to enclose Kanniyakumari district
with a margin. It is NOT a boundary and must not be shown or used as one. Import the
official district boundary (e.g. from Survey of India / ISRO Bhuvan / state GIS) as an
administrative_boundary dataset; a project's own study_area then takes precedence.
"""

from dataclasses import dataclass

from shapely.geometry import box


@dataclass(frozen=True)
class StudyArea:
    key: str
    name: str
    state: str
    request_bbox: tuple[float, float, float, float]  # minLon, minLat, maxLon, maxLat
    note: str

    def as_dict(self) -> dict:
        return {"key": self.key, "name": self.name, "state": self.state,
                "request_bbox": list(self.request_bbox), "is_boundary": False,
                "note": self.note, "geometry": box(*self.request_bbox).__geo_interface__}


KANNIYAKUMARI = StudyArea(
    key="kanniyakumari",
    name="Kanniyakumari district",
    state="Tamil Nadu",
    request_bbox=(77.05, 8.0, 77.65, 8.65),
    note="Approximate request envelope enclosing the district with a margin. Not a "
         "boundary: import the official district boundary for any analysis.",
)

STUDY_AREAS = {KANNIYAKUMARI.key: KANNIYAKUMARI}
DEFAULT_STUDY_AREA = KANNIYAKUMARI
