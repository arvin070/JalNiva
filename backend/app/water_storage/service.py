"""M21 service: reviewed design water levels + DEM + flow model + M09 runoff → storage,
seasonal water balance, recharge, uncertainty and affected-land overlays."""

import calendar
import uuid
from typing import Any

from geoalchemy2.shape import to_shape
from rasterio.features import shapes
from rasterio.windows import Window
from rasterio.windows import transform as win_tr
from shapely import STRtree
from shapely.geometry import mapping, shape
from shapely.ops import unary_union
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import NotFoundError, ValidationAppError
from app.hydro import rainfall as rf
from app.ingest.storage import ObjectStore
from app.models.design import DesignRecord, DesignRevision
from app.models.geo import CandidateSite, LandParcel
from app.models.hydro import AnalysisResult
from app.models.project import Project
from app.processing import hydrology as hy
from app.processing.candidates_job import Grid, _job, _products
from app.services.processing_io import input_version
from app.siting import footprints as fp
from app.water_storage import engine as ws

DEFAULT_VERTICAL_ERROR_M = 2.0
SEARCH_RADIUS_M = 1500.0
LIMITATIONS = [
    "Storage is computed from the DEM surface; vegetation, buildings and DEM smoothing "
    "bias the bed level and therefore the volume.",
    "The design water depth (survey datum) is applied above the DEM elevation of the site "
    "cell; the two datums are not otherwise reconciled.",
    "Siltation, seepage through the structure and withdrawals are not modelled.",
    "Available runoff transfers the analysed watershed's runoff depth to the site "
    "catchment; upstream structures and abstractions are not deducted.",
    "Evaporation and recharge are computed only from rates supplied with a source; "
    "recharge is percolation from the stored water, not a groundwater-level prediction.",
    "Planning estimates only: not for design, safety or water-allocation decisions.",
]


def _design(db: Session, c: CandidateSite, design_id: uuid.UUID | None):
    q = select(DesignRecord).where(DesignRecord.project_id == c.project_id,
                                   DesignRecord.candidate_site_id == c.id)
    if design_id:
        q = q.where(DesignRecord.id == design_id)
    r = db.scalar(q.where(DesignRecord.status == "concept_reviewed")
                  .order_by(DesignRecord.reviewed_at.desc()))
    if r is None:
        return None, None
    rev = db.scalar(select(DesignRevision).where(DesignRevision.record_id == r.id,
                                                 DesignRevision.revision == r.current_revision))
    return r, rev


def water_level(structure: str, rev: DesignRevision) -> dict[str, Any]:
    """Full-supply depth above bed from reviewed design inputs (never assumed)."""
    v = {k: i["value"] for k, i in rev.inputs.items()}
    if structure == "check_dam" and "weir_height_m" in v:
        return {"depth_above_bed_m": v["weir_height_m"], "basis": "crest of weir "
                "(weir_height_m above bed)", "bed_level_survey_m": v.get("bed_level_m")}
    if structure == "percolation_tank" and v.get("storage_contours") and "bed_level_m" in v:
        top = v["storage_contours"][-1]["level_m"]
        return {"depth_above_bed_m": round(top - v["bed_level_m"], 3),
                "basis": "highest surveyed storage contour (full supply level)",
                "bed_level_survey_m": v["bed_level_m"], "fsl_survey_m": top}
    if structure == "farm_pond" and "depth_m" in v:
        return {"depth_above_bed_m": v["depth_m"], "basis": "excavated pond depth",
                "excavated": True}
    return {}


def _runoff(db, project_id, rid) -> dict[str, Any] | None:
    if rid is None:
        return None
    r = db.get(AnalysisResult, rid)
    if r is None or r.project_id != project_id or \
            r.kind not in ("runoff_seasonal", "runoff_season"):
        raise NotFoundError("Seasonal runoff result (M09, mode=seasonal) not found")
    agg = r.result["aggregate"]
    season = r.result["rainfall"]["season"]
    months = list(range(1, 13)) if season == "annual" else list(rf.SEASONS[season])
    return {"result_id": str(r.id), "season": season, "months": months,
            "runoff_mm": agg["runoff_mm"], "watershed_area_km2": agg["area_km2"],
            "is_demo_warning": [w for w in r.result.get("warnings", [])
                                if "DEMONSTRATION" in w]}


def _sourced(x: Any, name: str) -> tuple[float, str] | tuple[None, None]:
    if x is None:
        return None, None
    if not isinstance(x, dict) or "value" not in x or not x.get("source"):
        raise ValidationAppError(f"{name} must be {{value, source}}")
    return float(x["value"]), str(x["source"])


def _polys(mask, tr, to_ll, tol):
    g = unary_union([shape(s) for s, v in shapes(mask.astype("uint8"), mask=mask,
                                                 transform=tr) if v])
    return g, mapping(to_ll(g.simplify(tol)))


def estimate(db: Session, store: ObjectStore, project: Project, cands: list[CandidateSite],
             p: dict[str, Any]) -> dict[str, Any]:
    flow = _job(db, project.id, p["flow_job_id"], "flow")
    dem_id = p.get("dem_version_id") or flow.outputs["dem"]["dataset_version_id"]
    dv = input_version(db, project, dem_id, kinds=("dem",), formats=("geotiff",))
    dem = Grid(store.resolve(dv.storage_uri))
    f = _products(db, flow.id)
    model = hy.load_flow(store.resolve(f["flow_direction"].raster_uri),
                         store.resolve(f["flow_accumulation"].raster_uri),
                         store.resolve(dv.storage_uri))
    down = hy.downstream_index(model)
    cell = dem.res * dem.res
    meta = dv.metadata_ or {}
    sig, sig_src = _sourced(p.get("dem_vertical_error_m"), "dem_vertical_error_m")
    if sig is None and meta.get("vertical_accuracy_m") is not None:
        sig, sig_src = float(meta["vertical_accuracy_m"]), "DEM version metadata"
    assumptions = []
    if sig is None:
        sig, sig_src = DEFAULT_VERTICAL_ERROR_M, "ASSUMED default (no documented accuracy)"
        assumptions.append(f"DEM vertical error ±{sig} m assumed; supply the DEM's "
                           "documented accuracy as dem_vertical_error_m")
    terrain = {"dem_version_id": str(dv.id), "resolution_m": round(dem.res, 3),
               "crs": str(dem.crs), "vertical_datum": meta.get("vertical_datum"),
               "vertical_error_m": sig, "vertical_error_source": sig_src,
               "is_demo": dv.dataset.is_demo}
    runoff = _runoff(db, project.id, p.get("runoff_result_id"))
    evap = p.get("evaporation_mm_day")
    if evap is not None and (not isinstance(evap, dict) or not evap.get("source")
                             or not isinstance(evap.get("monthly"), dict)):
        raise ValidationAppError("evaporation_mm_day must be {monthly: {month: mm/day}, "
                                 "source}")
    evap_m = {int(k): float(v) for k, v in evap["monthly"].items()} if evap else None
    parcels = [(fp.to_m(dem.crs)(to_shape(x.geom)), x) for x in db.scalars(
        select(LandParcel).where(LandParcel.project_id == project.id))]
    tree = STRtree([g for g, _ in parcels]) if parcels else None
    to_ll = fp.to_ll(dem.crs)
    year = 2025  # non-leap reference year for month lengths
    dim = {m: calendar.monthrange(year, m)[1] for m in range(1, 13)}

    out = {}
    for c in cands:
        cid = str(c.id)
        cp = (p.get("per_candidate") or {}).get(cid, {})
        rec, rev = _design(db, c, cp.get("design_id"))
        row: dict[str, Any] = {"candidate_code": c.candidate_code,
                               "structure_type": c.structure_type, "limitations": []}
        out[cid] = row
        if rec is None:
            row.update(status="no_reviewed_design",
                       reason="Needs an M20 design for this candidate in status "
                              "'concept_reviewed'; water levels are never assumed")
            continue
        lvl = water_level(c.structure_type, rev)
        row["design"] = {"design_id": str(rec.id), "revision": rev.revision,
                         "template_version": rec.template_version, **lvl}
        if not lvl:
            row.update(status="water_level_not_in_design",
                       reason="Reviewed design lacks the inputs that define the water level")
            continue
        h = float(lvl["depth_above_bed_m"])
        dead, dead_src = _sourced(cp.get("dead_storage_depth_m"), "dead_storage_depth_m")
        perc, perc_src = _sourced(cp.get("percolation_mm_day"), "percolation_mm_day")
        if perc is None and cp.get("infiltration_reduction_factor") is not None:
            k, k_src = _sourced(cp["infiltration_reduction_factor"],
                                "infiltration_reduction_factor")
            test = rev.inputs.get("infiltration_test_mm_h")
            if test:
                perc = test["value"] * 24 * k
                perc_src = (f"design infiltration test {test['value']} mm/h × 24 × reduction "
                            f"factor {k} ({k_src})")

        pt = to_shape(c.geom)
        cell_rc = hy.to_cell(model, pt.x, pt.y)
        if lvl.get("excavated"):
            d = {k: v.get("value") for k, v in rev.derived.items()
                 if v.get("status") == "computed"}
            gross = d.get("volume_m3")
            area = d.get("top_area_m2")
            curve = [{"height_above_bed_m": 0.0, "area_m2": d.get("bottom_length_m", 0) *
                      d.get("bottom_width_m", 0), "volume_m3": 0.0},
                     {"height_above_bed_m": h, "area_m2": area, "volume_m3": gross}]
            st = {"area_m2": area, "volume_m3": gross, "mean_depth_m": None,
                  "max_depth_m": h, "depth_distribution": None}
            rng = {"volume_m3": [gross, gross], "area_m2": [area, area],
                   "basis": "excavated geometry from the reviewed design; DEM not used"}
            row["method"] = "prismoidal volume of the reviewed excavation (M20)"
            overlay = None
        else:
            if cell_rc is None:
                row.update(status="outside_terrain", reason="Site outside the flow model")
                continue
            up_full = hy.label_basins(model, [cell_rc[0] * model.shape[1] + cell_rc[1]],
                                      down) == 1
            r, col = cell_rc
            kk = int(SEARCH_RADIUS_M // dem.res)
            r0, c0 = max(0, r - kk), max(0, col - kk)
            win = dem.a[r0: r + kk + 1, c0: col + kk + 1]
            up = up_full[r0: r + kk + 1, c0: col + kk + 1]
            site = (r - r0, col - c0)
            bed = float(dem.a[r, col])
            curve = ws.eav_curve(win, up, site, bed, h + sig, cell)
            lo, mid, hi = (ws.at_level(win, up, site, bed + max(h + s, 0.0), cell)
                           for s in (-sig, 0.0, sig))
            gross, area = mid["volume_m3"], mid["area_m2"]
            st = {k: mid[k] for k in ("area_m2", "volume_m3", "mean_depth_m", "max_depth_m",
                                      "depth_distribution", "cells")}
            rng = {"volume_m3": [lo["volume_m3"], hi["volume_m3"]],
                   "area_m2": [lo["area_m2"], hi["area_m2"]],
                   "basis": f"water level ±{sig} m DEM vertical error"}
            row["method"] = ("DEM cells upstream of the site and connected to it, below "
                             "DEM site elevation + reviewed design depth")
            row["bed_level_dem_m"] = round(bed, 3)
            if mid["cells"] < ws.MIN_CELLS:
                row["limitations"].append(f"Only {mid['cells']} DEM cells inundated at "
                                          f"{dem.res:g} m resolution: too coarse for this "
                                          "structure; use the survey contours")
            if sig >= h:
                row["limitations"].append("DEM vertical error is not smaller than the water "
                                          "depth: the DEM estimate is indicative only")
            if hi["reached_search_limit"]:
                row["limitations"].append("Upper-range water spread reached the "
                                          f"{SEARCH_RADIUS_M:g} m search limit")
            tr = win_tr(Window(c0, r0, win.shape[1], win.shape[0]), dem.tr)
            g_mid, gj_mid = _polys(mid["mask"], tr, to_ll, dem.res / 2)
            g_hi, gj_hi = _polys(hi["mask"], tr, to_ll, dem.res / 2)
            overlay = {"inundation_geojson": gj_mid, "upper_range_geojson": gj_hi,
                       "parcels": []}
            if tree is not None:
                for i in tree.query(g_hi, predicate="intersects"):
                    pg, parcel = parcels[i]
                    a_mid, a_hi = g_mid.intersection(pg).area, g_hi.intersection(pg).area
                    if a_hi <= 0:
                        continue
                    overlay["parcels"].append({
                        "parcel_id": str(parcel.id), "survey_number": parcel.survey_number,
                        "subdivision": parcel.subdivision, "village": parcel.village,
                        "ownership_category": parcel.ownership_type,
                        "ownership_verified": parcel.ownership_verified,
                        "inundated_m2": round(a_mid, 1), "inundated_upper_m2": round(a_hi, 1)})
                overlay["parcels"].sort(key=lambda x: -x["inundated_upper_m2"])
            if lvl.get("fsl_survey_m") is not None:
                sv = rev.derived.get("storage_m3", {})
                if sv.get("status") == "computed":
                    row["survey_storage_m3"] = sv["value"]
                    row["dem_vs_survey_ratio"] = round(gross / sv["value"], 3) \
                        if sv["value"] else None

        dead_m3 = None
        if dead is not None:
            dead_m3 = ws.interp(curve, "height_above_bed_m", "volume_m3", dead)
        row.update(status="estimated", terrain=terrain if not lvl.get("excavated") else None,
                   elevation_area_volume=curve, at_full_supply=st, uncertainty=rng,
                   affected_land=overlay)
        row["storage"] = {
            "gross_m3": gross,
            "dead_m3": round(dead_m3, 1) if dead_m3 is not None else None,
            "usable_m3": round(gross - dead_m3, 1) if dead_m3 is not None else None,
            "usable_basis": (f"above dead-storage depth {dead} m ({dead_src})"
                             if dead is not None else
                             "not determined: give dead_storage_depth_m with its source"),
            "surface_area_m2": area,
        }

        # ---- runoff and seasonal water balance ----
        catch_km2 = None
        if cell_rc is not None:
            up_cells = int((hy.label_basins(model, [cell_rc[0] * model.shape[1] +
                                                    cell_rc[1]], down) == 1).sum()) \
                if lvl.get("excavated") else int(up_full.sum())
            catch_km2 = round(up_cells * cell / 1e6, 4)
        if runoff is None or catch_km2 is None:
            row["available_runoff"] = None
            row["water_balance"] = None
            row["limitations"].append("Water balance not computed: give runoff_result_id "
                                      "(M09 seasonal runoff)")
        else:
            scen = {k: v for k, v in runoff["runoff_mm"].items() if v is not None}
            row["available_runoff"] = {
                "catchment_km2": catch_km2, "season": runoff["season"],
                "runoff_result_id": runoff["result_id"],
                "runoff_mm": scen,
                "volume_m3": {k: round(v / 1000 * catch_km2 * 1e6, 1) for k, v in scen.items()},
                "basis": "M09 seasonal runoff depth × site catchment from the flow model"}
            balances = {}
            for name, q_mm in scen.items():
                vol = q_mm / 1000 * catch_km2 * 1e6
                n = len(runoff["months"])
                monthly = {m: vol / n for m in runoff["months"]}
                balances[name] = ws.water_balance(curve, gross or 0.0, dead_m3 or 0.0, monthly,
                                                  evap_m, perc, runoff["months"], dim)
            row["water_balance"] = {
                "scenarios": balances,
                "inflow_distribution": "season runoff spread evenly over its months",
                "evaporation": {"source": evap["source"]} if evap else
                "not computed (no evaporation data supplied)",
                "percolation_mm_day": perc, "percolation_source": perc_src}
            rech = [b["recharge_m3"] for b in balances.values() if b["recharge_m3"] is not None]
            row["estimated_recharge"] = {
                "range_m3": [min(rech), max(rech)] if rech else None,
                "by_scenario_m3": {k: b["recharge_m3"] for k, b in balances.items()},
                "basis": "percolation from stored water over the season" if rech else
                "not estimated: give percolation_mm_day (or infiltration_reduction_factor "
                "with a design infiltration test) with its source"}
            if runoff["is_demo_warning"]:
                row["limitations"].append("Runoff result is based on demonstration data")
        if terrain["is_demo"] and not lvl.get("excavated"):
            row["limitations"].append("DEMONSTRATION DEM: storage figures are not real")
    return {"candidates": out, "assumptions": assumptions, "limitations": LIMITATIONS,
            "terrain": terrain, "flow_job_id": str(flow.id)}
