"""M17 land ownership and cadastral analysis.

Ownership categories come ONLY from authorised cadastral records, via an explicit mapping
from the record's own category text. Nothing is inferred from satellite imagery, land
cover or location; an unmapped or absent category stays "unknown".
"""

from collections import defaultdict
from typing import Any

from geoalchemy2.shape import to_shape
from shapely import STRtree
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import ValidationAppError
from app.ingest.storage import ObjectStore
from app.models.geo import CandidateSite, LandParcel
from app.models.project import Project
from app.processing import hydrology as hy
from app.processing.candidates_job import Grid, _job, _products
from app.services.processing_io import input_version
from app.siting import footprints as fp

CATEGORIES = ("government", "private", "community", "forest", "disputed", "mixed", "unknown")
# Provisional screening scores for land feasibility (0–1); configurable per run.
FEASIBILITY = {"government": 0.8, "community": 0.6, "private": 0.5, "mixed": 0.4,
               "unknown": 0.3, "forest": 0.2, "disputed": 0.0}
NOTE = ("Ownership is taken from authorised records only and must be verified with the "
        "revenue department; nothing here is a title opinion or an acquisition decision.")


def classify(raw: str | None, disputed: bool, mapping: dict[str, str]) -> str:
    if disputed:
        return "disputed"
    if raw is None or str(raw).strip() == "":
        return "unknown"
    return mapping.get(str(raw).strip(), "unknown")


def checklist(p: LandParcel) -> list[str]:
    ref = f"S.No. {p.survey_number or '?'}{'/' + p.subdivision if p.subdivision else ''}, " \
          f"{p.village or '?'} village, {p.taluk or '?'} taluk"
    items = [f"Obtain current revenue records (e.g. Chitta, Adangal) for {ref}.",
             f"Obtain the FMB (Field Measurement Book) sketch and verify boundaries on ground "
             f"for {ref}.",
             "Confirm the land classification with the Village Administrative Officer (VAO)."]
    cat = p.ownership_type
    if cat == "government":
        items.append("Check the government land classification (e.g. poramboke type) and the "
                     "permission or alienation needed from the revenue department.")
    if cat == "private":
        items.append("Owner consent, purchase or acquisition under the Right to Fair "
                     "Compensation and Transparency in Land Acquisition, Rehabilitation and "
                     "Resettlement Act, 2013 (verify the applicable route).")
    if cat == "community":
        items.append("Gram Sabha / Panchayat resolution for use of community land.")
    if cat == "forest":
        items.append("Forest land: forest clearance is needed (see environmental screening).")
    if cat == "disputed":
        items.append("Record shows a dispute: obtain its legal status before any work.")
    if cat in ("unknown", "mixed"):
        items.append("Ownership category is unclear in the record: verify every holding.")
    if not p.ownership_verified:
        items.append("Mark ownership as verified only after checking the records above.")
    return items


def analyse(db: Session, store: ObjectStore, project: Project, cands: list[CandidateSite],
            p: dict[str, Any]) -> dict[str, Any]:
    flow = _job(db, project.id, p["flow_job_id"], "flow") if p.get("flow_job_id") else None
    dem_id = p.get("dem_version_id") or (flow.outputs["dem"]["dataset_version_id"]
                                          if flow else None)
    if dem_id is None:
        raise ValidationAppError("Give dem_version_id or flow_job_id")
    dv = input_version(db, project, dem_id, kinds=("dem",), formats=("geotiff",))
    dem = Grid(store.resolve(dv.storage_uri))
    model = down = None
    if flow:
        f = _products(db, flow.id)
        model = hy.load_flow(store.resolve(f["flow_direction"].raster_uri),
                             store.resolve(f["flow_accumulation"].raster_uri),
                             store.resolve(dv.storage_uri))
        down = hy.downstream_index(model)
    to_m = fp.to_m(dem.crs)
    feas = {**FEASIBILITY, **(p.get("feasibility_scores") or {})}
    parcels = [(to_m(to_shape(x.geom)), x) for x in db.scalars(select(LandParcel).where(
        LandParcel.project_id == project.id))]
    tree = STRtree([g for g, _ in parcels]) if parcels else None
    heights = {**fp.IMPOUNDING, **(p.get("water_height_m") or {})}
    routes = p.get("access_routes") or {}

    out = {}
    for c in cands:
        pt = to_shape(c.geom)
        x, y = to_m(pt).x, to_m(pt).y
        comps = {"footprint": fp.footprint(c.structure_type, x, y, p.get("footprint_radius_m"))}
        notes = []
        if c.structure_type in heights and model is not None:
            cell = hy.to_cell(model, pt.x, pt.y)
            up = hy.label_basins(model, [cell[0] * model.shape[1] + cell[1]], down) == 1 \
                if cell else None
            g, _st = fp.inundation(dem, x, y, heights[c.structure_type], up)
            if g is not None:
                comps["inundation"] = g
        elif c.structure_type in heights:
            notes.append("Inundation not assessed (needs flow_job_id)")
        acc = fp.access(routes.get(str(c.id)), dem.crs)
        if acc is not None:
            comps["access_route"] = acc[1]
        affected: dict[str, dict] = {}
        for comp, g in comps.items():
            if tree is None:
                break
            for i in tree.query(g, predicate="intersects"):
                pg, parcel = parcels[i]
                area = g.intersection(pg).area
                if area <= 0:
                    continue
                a = affected.setdefault(str(parcel.id), {
                    "parcel_id": str(parcel.id), "survey_number": parcel.survey_number,
                    "subdivision": parcel.subdivision, "village": parcel.village,
                    "taluk": parcel.taluk, "district": parcel.district,
                    "land_classification": parcel.land_classification,
                    "ownership_category": parcel.ownership_type,
                    "ownership_category_in_record": parcel.ownership_category_source,
                    "ownership_verified": parcel.ownership_verified,
                    "source_dataset_version_id": str(parcel.dataset_version_id)
                    if parcel.dataset_version_id else None,
                    "parcel_area_m2": round(pg.area, 1), "affected_m2": {},
                    "checklist": checklist(parcel)})
                a["affected_m2"][comp] = round(a["affected_m2"].get(comp, 0) + area, 1)
        for a in affected.values():
            tot = sum(a["affected_m2"].values())
            a["affected_total_m2"] = round(tot, 1)
            a["affected_fraction_of_parcel"] = round(tot / a["parcel_area_m2"], 4) \
                if a["parcel_area_m2"] else None
        cats = {a["ownership_category"] for a in affected.values()}
        total_need = {k: round(g.area, 1) for k, g in comps.items()}
        covered = sum(a["affected_m2"].get("footprint", 0) for a in affected.values())
        uncovered = max(0.0, total_need["footprint"] - covered)
        if not affected:
            status = "unknown"
        elif "disputed" in cats:
            status = "disputed"
        elif "forest" in cats:
            status = "forest"
        elif len(cats) > 1 or "mixed" in cats:
            status = "mixed"
        else:
            status = next(iter(cats))
        if affected:
            w = {k: v["affected_total_m2"] for k, v in affected.items()}
            score = sum(feas[affected[k]["ownership_category"]] * w[k] for k in w) / sum(w.values())
            score = 0.0 if status == "disputed" else score
        else:
            score = feas["unknown"]
        flags = []
        if status == "unknown":
            flags.append("no_cadastral_coverage_or_unknown_category")
        if "private" in cats:
            flags.append("private_land_needs_consent_or_acquisition")
        if "disputed" in cats:
            flags.append("disputed_land")
        if "forest" in cats:
            flags.append("forest_land")
        if status == "mixed":
            flags.append("mixed_ownership")
        if len(affected) > 3:
            flags.append(f"many_parcels:{len(affected)}")
        if any((a["affected_fraction_of_parcel"] or 0) > 0.5 for a in affected.values()):
            flags.append("large_share_of_a_parcel")
        if any(not a["ownership_verified"] for a in affected.values()):
            flags.append("ownership_unverified")
        if uncovered > 1:
            flags.append("footprint_partly_outside_cadastral_data")
        by_cat: dict[str, float] = defaultdict(float)
        for a in affected.values():
            by_cat[a["ownership_category"]] += a["affected_total_m2"]
        out[str(c.id)] = {
            "candidate_code": c.candidate_code, "structure_type": c.structure_type,
            "land_status": status, "land_feasibility": round(score, 3),
            "parcels": sorted(affected.values(), key=lambda a: -a["affected_total_m2"]),
            "land_requirement": {"by_component_m2": total_need,
                                 "by_ownership_m2": {k: round(v, 1) for k, v in by_cat.items()},
                                 "parcels_affected": len(affected),
                                 "footprint_outside_cadastral_m2": round(uncovered, 1)},
            "acquisition_risk_flags": flags, "notes": notes}
    return {"candidates": out, "feasibility_scores": feas, "note": NOTE,
            "assumptions": {"footprint_radius_m": {**fp.FOOTPRINT_RADIUS_M,
                                                   **(p.get("footprint_radius_m") or {})},
                            "water_height_m": heights}}
