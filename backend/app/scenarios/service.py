"""M22 service: build the structure network from the flow model and an M21 estimate, run
before/after daily water balances for each scenario, and assemble map layers."""

import calendar
import uuid
from datetime import date
from typing import Any

import numpy as np
from geoalchemy2.shape import to_shape
from rasterio.features import shapes
from shapely.geometry import mapping, shape
from shapely.ops import unary_union
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.exceptions import NotFoundError, ValidationAppError
from app.hydro import rainfall as rf
from app.ingest.storage import ObjectStore
from app.models.design import DesignRecord, DesignRevision
from app.models.geo import CandidateSite, DatasetVersion, Structure
from app.models.hydro import AnalysisResult
from app.models.project import Project
from app.models.scenarios import HydraulicImport
from app.processing import hydrology as hy
from app.processing.candidates_job import _job, _products
from app.scenarios import engine as se
from app.services import runoff as rsvc
from app.siting import footprints as fp

PATTERN_PCT = {"baseline": 25.0, "dry": 20.0, "normal": 50.0, "heavy": 80.0}
NOTICE = ("CONCEPTUAL SCENARIOS. Daily water balance for planning comparison only; not a "
          "validated flood forecast, a design flood or an engineering safety assessment. "
          "Specialist results are shown separately with their own provenance.")


def _result(db, project_id, rid, kind) -> AnalysisResult:
    r = db.get(AnalysisResult, rid)
    ok = (kind,) if kind != "runoff_seasonal" else ("runoff_seasonal", "runoff_season")
    if r is None or r.project_id != project_id or r.kind not in ok:
        raise NotFoundError(f"{kind} result not found in this project")
    return r


def _capacity(db, design_id) -> float | None:
    rec = db.get(DesignRecord, uuid.UUID(design_id)) if design_id else None
    if rec is None:
        return None
    rev = db.scalar(select(DesignRevision).where(DesignRevision.record_id == rec.id,
                                                 DesignRevision.revision ==
                                                 rec.current_revision))
    w = (rev.derived or {}).get("weir_discharge_m3s", {}) if rev else {}
    return w.get("value") if w.get("status") == "computed" else None


def run(db: Session, store: ObjectStore, project: Project, p: dict[str, Any]) -> dict[str, Any]:
    st = _result(db, project.id, p["water_storage_result_id"], "water_storage")
    ro = _result(db, project.id, p["runoff_result_id"], "runoff_seasonal")
    flow = _job(db, project.id, uuid.UUID(st.result["flow_job_id"]), "flow")
    f = _products(db, flow.id)
    dv = db.get(DatasetVersion, uuid.UUID(st.result["terrain"]["dem_version_id"]))
    model = hy.load_flow(store.resolve(f["flow_direction"].raster_uri),
                         store.resolve(f["flow_accumulation"].raster_uri),
                         store.resolve(dv.storage_uri))
    down = hy.downstream_index(model)
    cell_area = abs(model.transform.a * model.transform.e)

    rows = {cid: r for cid, r in st.result["candidates"].items()
            if r["status"] == "estimated" and (p.get("candidate_ids") is None
                                               or cid in p["candidate_ids"])}
    if not rows:
        raise ValidationAppError("The storage estimate has no estimated structures")
    params21 = st.params or {}
    cells, warnings = {}, []
    for cid in list(rows):
        c = db.get(CandidateSite, uuid.UUID(cid))
        pt = to_shape(c.geom)
        cell = hy.to_cell(model, pt.x, pt.y)
        if cell is None:
            warnings.append(f"{rows[cid]['candidate_code']}: outside the flow model; skipped")
            rows.pop(cid)
            continue
        cells[cid] = cell[0] * model.shape[1] + cell[1]
    ids = list(rows)
    if not ids:
        raise ValidationAppError("No structure lies inside the flow model")
    # incremental catchments: each cell drains to the first structure downstream of it
    lab = hy.label_basins(model, [cells[k] for k in ids], down)
    flat_down = down.ravel() if down.ndim > 1 else down
    at = {v: k for k, v in cells.items()}
    nodes: dict[str, dict] = {}
    for i, k in enumerate(ids, start=1):
        j, ds = int(flat_down[cells[k]]), None
        steps = 0
        while j >= 0 and steps < flat_down.size:
            if j in at:
                ds = at[j]
                break
            j = int(flat_down[j])
            steps += 1
        r = rows[k]
        pc = (r.get("water_balance") or {}).get("percolation_mm_day")
        if pc is None:
            pcp = (params21.get("per_candidate") or {}).get(k, {}).get("percolation_mm_day")
            pc = pcp["value"] if pcp else None
        nodes[k] = {"downstream": ds, "curve": r["elevation_area_volume"],
                    "gross_m3": r["storage"]["gross_m3"] or 0.0,
                    "dead_m3": r["storage"]["dead_m3"] or 0.0, "perc_mm_day": pc,
                    "capacity_m3s": _capacity(db, r["design"]["design_id"]),
                    "incremental_km2": round(float((lab == i).sum()) * cell_area / 1e6, 4),
                    "accumulation": float(model.acc.ravel()[cells[k]]),
                    "code": r["candidate_code"], "structure_type": r["structure_type"]}
    order = sorted(ids, key=lambda k: nodes[k]["accumulation"])

    season = ro.result["rainfall"]["season"]
    months = list(range(1, 13)) if season == "annual" else list(rf.SEASONS[season])
    year = 2025
    days = sum(calendar.monthrange(year, m)[1] for m in months)
    month_of_day = np.concatenate([[m] * calendar.monthrange(year, m)[1] for m in months])
    evap = p.get("evaporation_mm_day") or params21.get("evaporation_mm_day")
    evap_d = None
    if evap:
        mm = {int(k): float(v) for k, v in evap["monthly"].items()}
        evap_d = np.array([mm.get(int(m), 0.0) for m in month_of_day])
    else:
        warnings.append("No evaporation data: evaporation losses are not included")

    # daily rainfall pattern of a representative year, when observations exist
    series, stats = None, None
    sid = ro.result["rainfall"].get("station_id")
    if sid and season != "annual":
        try:
            _, series = rsvc.station_series(db, project, sid, None)
            stats = rf.analyse(series, 0.9)
        except (ValidationAppError, NotFoundError):
            series = None
    scen = se.scenario_depths(ro.result["aggregate"]["runoff_mm"], p.get("future"))
    if not scen:
        raise ValidationAppError("Runoff result has no scenario percentiles")
    results: dict[str, Any] = {}
    for name, sc in scen.items():
        kind = sc.get("kind", name)
        pattern_year, rain = None, None
        if series is not None and stats is not None:
            pattern_year = rf.representative_year(stats, season,
                                                  PATTERN_PCT.get(kind, 50.0))
            if pattern_year:
                by = dict(series)
                rain = [by.get(d, 0.0) for d in _season_dates(pattern_year, months)]
        w, wbasis = se.daily_pattern(days, rain)
        local = {k: sc["runoff_mm"] / 1000 * nodes[k]["incremental_km2"] * 1e6 * w
                 for k in order}
        before = se.network_balance(nodes, order, local, evap_d, with_works=False)
        after = se.network_balance(nodes, order, local, evap_d, with_works=True)
        terminal = [k for k in order if nodes[k]["downstream"] is None]
        down_av = {k: {"before_m3": before["nodes"][k]["outflow_m3"],
                       "after_m3": after["nodes"][k]["outflow_m3"]} for k in terminal}
        for v in down_av.values():
            v["reduction_pct"] = round(100 * (1 - v["after_m3"] / v["before_m3"]), 1) \
                if v["before_m3"] else None
        results[name] = {
            "runoff_mm": sc["runoff_mm"], "basis": sc["basis"], "kind": kind,
            "daily_pattern": wbasis, "pattern_year": pattern_year,
            "structures": {k: {**after["nodes"][k],
                               "retained_m3": round(after["nodes"][k]["inflow_m3"] -
                                                    after["nodes"][k]["outflow_m3"], 2)}
                           for k in order},
            "downstream_availability": down_av,
            "network_outflow_m3": {"before": before["mass_balance"]["leaving_network_m3"],
                                   "after": after["mass_balance"]["leaving_network_m3"]},
            "mass_balance": after["mass_balance"],
            "series": {k: after["series"][k]["storage_m3"] for k in order},
            "warnings": [f"{nodes[k]['code']}: {x}" for k in order
                         for x in after["nodes"][k]["overflow_indicators"]]}
        if abs(after["mass_balance"]["error_m3"]) > 1e-3 * max(1.0, after["mass_balance"][
                "runoff_in_m3"]):
            raise RuntimeError("Mass balance not conserved")  # guard: should never happen
    existing = db.scalar(select(func.count()).select_from(Structure).where(
        Structure.project_id == project.id,
        Structure.lifecycle.in_(("existing", "completed", "under_construction"))))
    if existing:
        warnings.append(f"{existing} existing structure(s) in the project are not modelled "
                        "(no storage curves); actual downstream availability may be lower")
    imports = [{"id": str(h.id), "software": h.software, "scenario_name": h.scenario_name,
                "result_type": h.result_type, "status": h.status,
                "candidate_site_id": str(h.candidate_site_id) if h.candidate_site_id else None,
                "validation_statement": h.validation_statement,
                "label": "SPECIALIST RESULT (external; not produced by JALNIVA)"}
               for h in db.scalars(select(HydraulicImport).where(
                   HydraulicImport.project_id == project.id,
                   HydraulicImport.status != "rejected"))]
    return {"notice": NOTICE, "season": season, "days": days, "months": months,
            "network": {k: {kk: nodes[k][kk] for kk in ("code", "structure_type", "downstream",
                                                       "incremental_km2", "gross_m3",
                                                       "capacity_m3s")} for k in order},
            "order_upstream_to_downstream": order, "scenarios": results,
            "inputs": {"water_storage_result_id": str(st.id), "runoff_result_id": str(ro.id),
                       "flow_job_id": str(flow.id),
                       "evaporation": (evap or {}).get("source")},
            "assumptions": [
                "Runoff depth of the M09 result applies uniformly over each incremental "
                "catchment.",
                "Structures are empty at the start of the season.",
                "Spill passes to the next structure downstream on the same day.",
                "Percolation is recharge from stored water at the M21 rate.",
                "Withdrawals, seepage through structures and channel losses are ignored."],
            "warnings": warnings, "specialist_results": imports,
            "_labels": lab, "_model": model, "_ids": ids}


def _season_dates(year: int, months: list[int]) -> list[date]:
    return [date(year, m, d) for m in months
            for d in range(1, calendar.monthrange(year, m)[1] + 1)]


def catchment_layer(out: dict[str, Any], db: Session) -> dict[str, Any]:
    """Comparative map: incremental catchments and structure points with before/after.
    Removes the in-memory raster entries from `out`."""
    lab, model, ids = out.pop("_labels"), out.pop("_model"), out.pop("_ids")
    to_ll = fp.to_ll(model.crs)
    feats = []
    for n, k in enumerate(ids, start=1):
        m = lab == n
        if not m.any():
            continue
        g = unary_union([shape(g) for g, v in shapes(m.astype("uint8"), mask=m,
                                                     transform=model.transform) if v])
        feats.append({"type": "Feature",
                      "geometry": mapping(to_ll(g.simplify(abs(model.transform.a) / 2))),
                      "properties": {"layer": "incremental_catchment", "candidate_id": k,
                                     "candidate_code": out["network"][k]["code"],
                                     "area_km2": out["network"][k]["incremental_km2"]}})
    for k in ids:
        c = db.get(CandidateSite, uuid.UUID(k))
        props = {"layer": "structure", "candidate_id": k,
                 "candidate_code": out["network"][k]["code"],
                 "downstream": out["network"][k]["downstream"]}
        for name, sc in out["scenarios"].items():
            s = sc["structures"][k]
            props[f"{name}_inflow_m3"] = s["inflow_m3"]
            props[f"{name}_retained_m3"] = s["retained_m3"]
            props[f"{name}_spill_days"] = s["spill_days"]
        feats.append({"type": "Feature", "geometry": mapping(to_shape(c.geom)),
                      "properties": props})
    return {"type": "FeatureCollection", "features": feats,
            "properties": {"notice": out["notice"]}}
