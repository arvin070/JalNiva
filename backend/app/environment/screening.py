"""M16 environmental impact screening of candidate structures.

Each candidate is screened through three geometries (assumed footprint, potential
inundation, optional access route) against environmental layers using versioned rules.
Outputs are review flags and affected-area estimates. The system never issues
environmental clearance; flagged items go to the named reviewing authority.
"""

from collections import defaultdict
from typing import Any

from geoalchemy2.shape import to_shape
from shapely import STRtree
from shapely.geometry import mapping
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.exceptions import ValidationAppError
from app.ingest.storage import ObjectStore
from app.models.geo import CandidateSite, DatasetVersion, EnvironmentalFeature
from app.models.project import Project
from app.processing import hydrology as hy
from app.processing.candidates_job import Grid, _job, _products
from app.services.processing_io import input_version
from app.siting import footprints as fp

DISCLAIMER = ("Screening only. JALNIVA does not issue environmental clearance or "
              "permission; every flag must be resolved by the named authority.")
CATEGORIES = ("protected_area", "forest", "eco_restriction", "wetland", "water_body",
              "sensitive_habitat", "coastal_regulation", "agriculture")


def validate_rules(content: dict) -> list[str]:
    errs = [f"missing '{k}'" for k in ("kind", "version", "actions", "categories")
            if k not in content]
    if errs:
        return errs
    for name, a in content["actions"].items():
        if not 0 <= a.get("weight", -1) <= 1 or not isinstance(a.get("blocking"), bool):
            errs.append(f"action {name}: weight in [0,1] and boolean blocking are required")
    for name, c in content["categories"].items():
        if c.get("action") not in content["actions"]:
            errs.append(f"category {name}: unknown action '{c.get('action')}'")
        if not c.get("references"):
            errs.append(f"category {name}: at least one source reference is required")
        if c.get("buffer_m", 0) < 0:
            errs.append(f"category {name}: buffer_m must be ≥ 0")
    if not content.get("effective_from"):
        errs.append("effective_from is required")
    return errs


def screen(db: Session, store: ObjectStore, project: Project, cands: list[CandidateSite],
           rules: dict, rules_meta: dict, p: dict[str, Any]) -> dict[str, Any]:
    flow = _job(db, project.id, p["flow_job_id"], "flow") if p.get("flow_job_id") else None
    dem_id = p.get("dem_version_id") or (flow.outputs["dem"]["dataset_version_id"]
                                          if flow else None)
    if dem_id is None:
        raise ValidationAppError("Give dem_version_id or flow_job_id (CRS and terrain are "
                                 "needed)")
    dv = input_version(db, project, dem_id, kinds=("dem",), formats=("geotiff",))
    dem = Grid(store.resolve(dv.storage_uri))
    model = down = None
    if flow:
        f = _products(db, flow.id)
        model = hy.load_flow(store.resolve(f["flow_direction"].raster_uri),
                             store.resolve(f["flow_accumulation"].raster_uri),
                             store.resolve(dv.storage_uri))
        down = hy.downstream_index(model)
    to_m, to_ll = fp.to_m(dem.crs), fp.to_ll(dem.crs)

    feats, coverage = [], defaultdict(list)
    for e in db.scalars(select(EnvironmentalFeature).where(or_(
            EnvironmentalFeature.project_id == project.id,
            EnvironmentalFeature.project_id.is_(None)))):
        feats.append((to_m(to_shape(e.geom)), e))
        if e.dataset_version_id:
            v = db.get(DatasetVersion, e.dataset_version_id)
            if v is not None and v.footprint is not None:
                coverage[e.category].append(to_shape(v.footprint))
    tree = STRtree([g for g, _ in feats]) if feats else None
    cats = rules["categories"]
    actions = rules["actions"]
    radii = p.get("footprint_radius_m") or {}
    heights = {**fp.IMPOUNDING, **(p.get("water_height_m") or {})}
    routes = p.get("access_routes") or {}

    out = {}
    for c in cands:
        pt = to_shape(c.geom)
        x, y = to_m(pt).x, to_m(pt).y
        comps: dict[str, Any] = {"footprint": fp.footprint(c.structure_type, x, y, radii)}
        geo_out: dict[str, Any] = {"footprint": {"area_m2": round(comps["footprint"].area, 1),
                                                 "assumed": True}}
        if c.structure_type in heights:
            upstream = None
            if model is not None:
                cell = hy.to_cell(model, pt.x, pt.y)
                if cell:
                    upstream = hy.label_basins(model, [cell[0] * model.shape[1] + cell[1]],
                                               down) == 1
            g, st = fp.inundation(dem, x, y, heights[c.structure_type], upstream)
            geo_out["inundation"] = st
            if g is not None:
                comps["inundation"] = g
                geo_out["inundation"]["geometry"] = mapping(to_ll(g))
        else:
            geo_out["inundation"] = {"assessed": False, "reason": "structure does not impound"}
        acc = fp.access(routes.get(str(c.id)), dem.crs)
        if acc is not None:
            line, corridor = acc
            comps["access_route"] = corridor
            geo_out["access_route"] = {"length_m": round(line.length, 1),
                                       "corridor_width_m": fp.ACCESS_WIDTH_M}
        else:
            geo_out["access_route"] = {"assessed": False, "reason": "no route supplied"}

        intersections, affected = [], defaultdict(float)
        risk, blocking, blocking_reasons = 0.0, False, []
        for comp_name, g in comps.items():
            if tree is None:
                break
            for i in tree.query(g.buffer(max(c_["buffer_m"] for c_ in cats.values()) or 0.01)):
                fg, e = feats[i]
                rule = cats.get(e.category)
                if rule is None:
                    continue
                direct = g.intersects(fg)
                near = not direct and g.buffer(rule.get("buffer_m", 0)).intersects(fg) \
                    and rule.get("buffer_m", 0) > 0
                if not (direct or near):
                    continue
                a = actions[rule["action"]]
                area = g.intersection(fg).area if direct else 0.0
                weight = a["weight"] if direct else a["weight"] * 0.5
                risk = max(risk, weight)
                if direct and a["blocking"]:
                    blocking = True
                    blocking_reasons.append(f"{comp_name} overlaps {e.category} "
                                            f"'{e.name or e.id}' ({rule['action']})")
                affected[f"{e.category}:{comp_name}"] += area
                intersections.append({
                    "component": comp_name, "category": e.category,
                    "feature": e.name, "feature_id": str(e.id), "legal_status": e.legal_status,
                    "relation": "overlaps" if direct else f"within {rule['buffer_m']} m buffer",
                    "affected_area_m2": round(area, 1),
                    "affected_fraction": round(area / g.area, 4) if g.area else 0,
                    "action": rule["action"], "references": rule["references"],
                    "reviewing_authority": rule.get("review"),
                    "source_dataset_version_id": str(e.dataset_version_id)
                    if e.dataset_version_id else None})
        reviews = {}
        for it in intersections:
            key = it["category"]
            r = reviews.setdefault(key, {"category": key, "action": it["action"],
                                         "reviewing_authority": it["reviewing_authority"],
                                         "references": it["references"], "components": set()})
            r["components"].add(it["component"])
        review_flags = [{**r, "components": sorted(r["components"])} for r in reviews.values()]
        not_screened = [k for k in cats if not any(cv.covers(pt) for cv in coverage.get(k, []))
                        and not any(it["category"] == k for it in intersections)]
        if not_screened:
            review_flags.append({"category": "missing_layers", "action": "review_required",
                                 "detail": "No authorised layer covers this site for: "
                                           + ", ".join(not_screened)})
        for comp_name in ("inundation", "access_route"):
            if not geo_out[comp_name].get("assessed", True) and \
                    geo_out[comp_name].get("reason") not in ("structure does not impound",):
                review_flags.append({"category": f"{comp_name}_not_assessed",
                                     "action": "review_required",
                                     "detail": geo_out[comp_name]["reason"]})
        out[str(c.id)] = {
            "candidate_code": c.candidate_code, "structure_type": c.structure_type,
            "geometries": geo_out, "intersections": intersections,
            "affected_area_m2": {k: round(v, 1) for k, v in affected.items()},
            "risk_score": round(risk, 3), "blocking": blocking,
            "blocking_reasons": blocking_reasons, "required_review_flags": review_flags,
            "not_screened_categories": not_screened,
            "summary": _summary(c, intersections, not_screened, blocking),
            "clearance_issued": False}
    return {"candidates": out, "rule_set": rules_meta, "disclaimer": DISCLAIMER,
            "assumptions": {"footprint_radius_m": {**fp.FOOTPRINT_RADIUS_M, **radii},
                            "water_height_m": heights,
                            "access_corridor_width_m": fp.ACCESS_WIDTH_M}}


def _summary(c, inter, missing, blocking) -> str:
    if not inter:
        base = "No overlap with the environmental layers available"
    else:
        cats = sorted({i["category"] for i in inter})
        base = f"Overlaps or lies near: {', '.join(cats)}"
    tail = f"; layers missing for {', '.join(missing)}" if missing else ""
    head = "BLOCKING ISSUE — " if blocking else ""
    return f"{head}{base}{tail}. No clearance is implied."

