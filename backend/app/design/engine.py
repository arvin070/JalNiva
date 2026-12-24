"""M20 conceptual design engine: unit validation, completeness, documented calculations.

The engine never proposes dimensions. Every dimension is an input entered by an engineer
with its source; the engine only converts units, checks plausibility and completeness,
and evaluates the calculations a template lists:
- "geometric" calculations (mensuration) run from any template version;
- "engineering" calculations run only from an engineer-approved template version.
"""

from typing import Any

from app.core.exceptions import ValidationAppError

UNITS: dict[str, dict[str, float]] = {
    "length": {"m": 1.0, "cm": 0.01, "mm": 0.001, "km": 1000.0, "ft": 0.3048},
    "area": {"m2": 1.0, "ha": 10_000.0, "km2": 1e6, "ft2": 0.09290304, "acre": 4046.8564224},
    "volume": {"m3": 1.0, "l": 0.001, "ft3": 0.028316846592},
    "rate": {"mm/h": 1.0, "cm/h": 10.0, "m/day": 1000 / 24},
    "ratio": {"h:v": 1.0},
    "percent": {"%": 1.0},
    "dimensionless": {"-": 1.0},
}
CANONICAL = {"length": "m", "area": "m2", "volume": "m3", "rate": "mm/h", "ratio": "h:v",
             "percent": "%", "dimensionless": "-"}
SOURCES = ("field_survey", "lab_test", "engineer_judgement", "gis_estimate", "record")
# Survey and foundation groups must come from the field before a concept can be approved.
FIELD_GROUPS = {"survey_measurements", "foundation", "site_geometry"}
NOTICE = ("CONCEPTUAL ONLY — NOT FOR CONSTRUCTION. Not a structural design, stability "
          "analysis or safety certification; detailed design and approval by a qualified "
          "engineer are required.")


def validate_templates(content: dict) -> list[str]:
    errs = [f"missing '{k}'" for k in ("kind", "version", "templates", "notice")
            if k not in content]
    for name, t in content.get("templates", {}).items():
        ids = [f["id"] for f in t.get("fields", [])]
        if len(ids) != len(set(ids)):
            errs.append(f"{name}: duplicate field ids")
        for f in t.get("fields", []):
            if f.get("dimension") not in (*UNITS, "text", "choice", "section_list",
                                          "contour_list"):
                errs.append(f"{name}/{f.get('id')}: unknown dimension")
        for c in t.get("calculations", []):
            if c.get("class") not in ("geometric", "engineering"):
                errs.append(f"{name}/{c.get('id')}: class must be geometric or engineering")
            if not c.get("reference"):
                errs.append(f"{name}/{c.get('id')}: a documented reference is required")
    return errs


def normalise(template: dict, raw: dict[str, Any]) -> tuple[dict, list[str]]:
    """raw: field id → {"value", "unit", "source"}. Returns canonical inputs + errors."""
    fields = {f["id"]: f for f in template["fields"]}
    out, errs = {}, []
    for fid, item in raw.items():
        f = fields.get(fid)
        if f is None:
            errs.append(f"{fid}: not a field of this template")
            continue
        if not isinstance(item, dict) or "value" not in item:
            errs.append(f"{fid}: give {{value, unit, source}}")
            continue
        src = item.get("source")
        if src not in SOURCES:
            errs.append(f"{fid}: source must be one of {SOURCES}")
            continue
        dim, v = f["dimension"], item["value"]
        if dim in UNITS:
            unit = str(item.get("unit", "")).strip().lower()
            if unit not in UNITS[dim]:
                errs.append(f"{fid}: unit '{item.get('unit')}' is not a {dim} unit "
                            f"({', '.join(UNITS[dim])})")
                continue
            try:
                value = float(v) * UNITS[dim][unit]
            except (TypeError, ValueError):
                errs.append(f"{fid}: value must be a number")
                continue
            lo, hi = f.get("range", (float("-inf"), float("inf")))
            if not lo <= value <= hi:
                errs.append(f"{fid}: {value:g} {CANONICAL[dim]} is outside the plausible range "
                            f"{lo}–{hi}; check the value and unit")
                continue
            out[fid] = {"value": round(value, 6), "unit": CANONICAL[dim], "source": src,
                        "entered": {"value": v, "unit": item.get("unit")}}
        elif dim == "choice":
            if v not in f["choices"]:
                errs.append(f"{fid}: choose one of {f['choices']}")
                continue
            out[fid] = {"value": v, "source": src}
        elif dim in ("section_list", "contour_list"):
            key = "chainage_m" if dim == "section_list" else "level_m"
            try:
                rows = sorted(({key: float(r[key]), "area_m2": float(r["area_m2"])} for r in v),
                              key=lambda r: r[key])
            except (TypeError, KeyError, ValueError):
                errs.append(f"{fid}: list of {{{key}, area_m2}} expected (metres, m²)")
                continue
            if len(rows) < 2 or any(r["area_m2"] < 0 for r in rows):
                errs.append(f"{fid}: at least two entries with non-negative areas")
                continue
            out[fid] = {"value": rows, "source": src}
        else:
            if not str(v).strip():
                errs.append(f"{fid}: empty text")
                continue
            out[fid] = {"value": str(v).strip(), "source": src}
    return out, errs


def completeness(template: dict, inputs: dict) -> dict[str, Any]:
    req = [f for f in template["fields"] if f.get("required")]
    missing = [f["id"] for f in req if f["id"] not in inputs]
    not_field = [f["id"] for f in template["fields"]
                 if f["group"] in FIELD_GROUPS and f["id"] in inputs
                 and inputs[f["id"]]["source"] == "gis_estimate"]
    by_group: dict[str, dict[str, int]] = {}
    for f in req:
        g = by_group.setdefault(f["group"], {"required": 0, "provided": 0})
        g["required"] += 1
        g["provided"] += f["id"] in inputs
    return {"complete": not missing, "missing_required": missing,
            "required_provided": f"{len(req) - len(missing)}/{len(req)}", "by_group": by_group,
            "unverified_field_inputs": not_field,
            "ready_for_review": not missing and not not_field}


def _aea(rows: list[dict], key: str) -> float:
    return sum((a["area_m2"] + b["area_m2"]) / 2 * (b[key] - a[key])
               for a, b in zip(rows, rows[1:], strict=False))


def calculate(name: str, template: dict, inputs: dict, template_approved: bool
              ) -> tuple[dict[str, Any], list[str]]:
    v = {k: i["value"] for k, i in inputs.items()}
    out: dict[str, Any] = {}
    errs: list[str] = []

    def put(cid, value, needs):
        calc = next(c for c in template["calculations"] if c["id"] == cid)
        if calc["class"] == "engineering" and not template_approved:
            out[cid] = {"status": "not_run", "reason": "engineering calculation; needs an "
                        "engineer-approved template version", "method": calc["method"]}
            return
        miss = [n for n in needs if n not in v]
        if miss:
            out[cid] = {"status": "not_run", "reason": f"missing inputs {miss}",
                        "method": calc["method"]}
            return
        out[cid] = {"status": "computed", "value": round(value(), 4), "class": calc["class"],
                    "method": calc["method"], "reference": calc["reference"],
                    "inputs_used": needs}

    if name == "check_dam":
        put("base_width_m", lambda: v["crest_width_m"] + (v["upstream_slope_h_per_v"] +
                                                         v["downstream_slope_h_per_v"]) *
            v["weir_height_m"], ["crest_width_m", "upstream_slope_h_per_v",
                                 "downstream_slope_h_per_v", "weir_height_m"])
        if out["base_width_m"]["status"] == "computed":
            bw = out["base_width_m"]["value"]
            put("section_area_m2", lambda: (v["crest_width_m"] + bw) / 2 * v["weir_height_m"],
                ["crest_width_m", "weir_height_m"])
            put("body_volume_m3", lambda: out["section_area_m2"]["value"] * v["crest_length_m"],
                ["crest_length_m"])
        put("storage_m3", lambda: _aea(v["upstream_sections"], "chainage_m"),
            ["upstream_sections"])
        put("weir_discharge_m3s", lambda: v["weir_coefficient"] * v["crest_length_m"] *
            v["head_over_crest_m"] ** 1.5, ["weir_coefficient", "crest_length_m",
                                            "head_over_crest_m"])
        if "weir_height_m" in v and "bank_height_m" in v and v["weir_height_m"] > v[
                "bank_height_m"]:
            errs.append("weir_height_m exceeds the surveyed bank height: inconsistent inputs")
        if "crest_length_m" in v and "stream_width_m" in v and v["crest_length_m"] < v[
                "stream_width_m"]:
            errs.append("crest_length_m is shorter than the surveyed stream width")
    elif name == "farm_pond":
        z = v.get("side_slope_h_per_v")
        put("bottom_length_m", lambda: v["top_length_m"] - 2 * z * v["depth_m"],
            ["top_length_m", "side_slope_h_per_v", "depth_m"])
        put("bottom_width_m", lambda: v["top_width_m"] - 2 * z * v["depth_m"],
            ["top_width_m", "side_slope_h_per_v", "depth_m"])
        put("top_area_m2", lambda: v["top_length_m"] * v["top_width_m"],
            ["top_length_m", "top_width_m"])
        bl, bwd = out["bottom_length_m"].get("value"), out["bottom_width_m"].get("value")
        if bl is not None and (bl <= 0 or bwd <= 0):
            errs.append("side slope and depth leave no pond bottom: inconsistent inputs")
            out.pop("bottom_length_m"), out.pop("bottom_width_m")
        elif bl is not None:
            def prismoid():
                d = v["depth_m"]
                at, ab = v["top_length_m"] * v["top_width_m"], bl * bwd
                am = (v["top_length_m"] + bl) / 2 * (v["top_width_m"] + bwd) / 2
                return d / 6 * (at + 4 * am + ab)
            put("volume_m3", prismoid, ["depth_m"])
    elif name == "percolation_tank":
        put("base_width_m", lambda: v["top_width_m"] + (v["upstream_slope_h_per_v"] +
                                                       v["downstream_slope_h_per_v"]) *
            v["embankment_height_m"], ["top_width_m", "upstream_slope_h_per_v",
                                       "downstream_slope_h_per_v", "embankment_height_m"])
        if out["base_width_m"]["status"] == "computed":
            bw = out["base_width_m"]["value"]
            put("section_area_m2", lambda: (v["top_width_m"] + bw) / 2 *
                v["embankment_height_m"], ["top_width_m", "embankment_height_m"])
            put("embankment_volume_m3", lambda: out["section_area_m2"]["value"] *
                v["embankment_length_m"], ["embankment_length_m"])
        put("storage_m3", lambda: _aea(v["storage_contours"], "level_m"), ["storage_contours"])
        if "storage_contours" in v and "embankment_height_m" in v and "bed_level_m" in v:
            top = v["storage_contours"][-1]["level_m"]
            if top > v["bed_level_m"] + v["embankment_height_m"]:
                errs.append("highest storage contour is above the embankment top: "
                            "inconsistent inputs")
    else:
        raise ValidationAppError(f"No template for {name}")
    return out, errs
