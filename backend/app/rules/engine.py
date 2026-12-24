"""Explainable rule engine for structure recommendation (M12).

Rules live in versioned JSON files (`app/rules/<kind>/<version>.json` for built-in
defaults; engineer-approved versions are exported under STORAGE_DIR/rules/). Each
condition names a parameter, an operator, a value, a severity (`required` or
`preferred`) and a plain-language reason, so every outcome can be explained.

Outcome per structure:
- not_suitable         a required condition fails (with the observed value and the rule)
- insufficient_data    no required condition fails but a required parameter is missing
- conditionally_suitable  all required pass; a preferred condition fails or is missing
- suitable             every condition passes

These are PRELIMINARY screening recommendations, never approved designs.
"""

import hashlib
import json
from pathlib import Path
from typing import Any

from app.core.exceptions import ValidationAppError

BUILTIN_DIR = Path(__file__).parent
OPS = ("==", "!=", "<", "<=", ">", ">=", "between", "in", "not_in")
SEVERITIES = ("required", "preferred")
BANNER = ("PRELIMINARY RECOMMENDATION — screening output from rules and available data. "
          "Not an approved design; a qualified engineer must investigate, design and approve "
          "any structure.")
STATUS_ORDER = {"suitable": 0, "conditionally_suitable": 1, "insufficient_data": 2,
                "not_suitable": 3}


def canonical(content: dict) -> bytes:
    return json.dumps(content, sort_keys=True, separators=(",", ":")).encode()


def checksum(content: dict) -> str:
    return hashlib.sha256(canonical(content)).hexdigest()


def builtin_versions(kind: str) -> dict[str, dict]:
    folder = BUILTIN_DIR / kind
    return {p.stem: json.loads(p.read_text()) for p in sorted(folder.glob("*.json"))}


def validate_structure_rules(content: dict) -> list[str]:
    """Schema check for a structure_recommendation rule set; returns problems."""
    errors = []
    for key in ("kind", "version", "parameters", "objectives", "structures"):
        if key not in content:
            errors.append(f"missing '{key}'")
    if errors:
        return errors
    if content["kind"] != "structure_recommendation":
        errors.append("kind must be 'structure_recommendation'")
    params = content["parameters"]
    seen_ids = set()
    for name, s in content["structures"].items():
        if not isinstance(s.get("conditions"), list) or not s["conditions"]:
            errors.append(f"{name}: conditions must be a non-empty list")
            continue
        for o in s.get("objectives", {}):
            if o not in content["objectives"]:
                errors.append(f"{name}: unknown objective '{o}'")
        for c in s["conditions"]:
            cid = c.get("id", "?")
            if cid in seen_ids:
                errors.append(f"{name}: duplicate condition id {cid}")
            seen_ids.add(cid)
            if c.get("param") not in params:
                errors.append(f"{name}/{cid}: unknown parameter '{c.get('param')}'")
            if c.get("op") not in OPS:
                errors.append(f"{name}/{cid}: operator must be one of {OPS}")
            if c.get("severity") not in SEVERITIES:
                errors.append(f"{name}/{cid}: severity must be required or preferred")
            if not c.get("reason"):
                errors.append(f"{name}/{cid}: a reason is required")
            if c.get("op") == "between" and not (isinstance(c.get("value"), list)
                                                 and len(c["value"]) == 2):
                errors.append(f"{name}/{cid}: 'between' needs [low, high]")
            if c.get("op") in ("in", "not_in") and not isinstance(c.get("value"), list):
                errors.append(f"{name}/{cid}: '{c.get('op')}' needs a list")
    return errors


def _test(op: str, observed: Any, value: Any) -> bool:
    if op == "==":
        return observed == value
    if op == "!=":
        return observed != value
    if op == "between":
        return value[0] <= observed <= value[1]
    if op == "in":
        return observed in value
    if op == "not_in":
        return observed not in value
    return {"<": observed < value, "<=": observed <= value, ">": observed > value,
            ">=": observed >= value}[op]


def _describe(c: dict) -> str:
    v = c["value"]
    if c["op"] == "between":
        return f"{c['param']} between {v[0]} and {v[1]}"
    if c["op"] in ("in", "not_in"):
        return f"{c['param']} {'in' if c['op'] == 'in' else 'not in'} {v}"
    return f"{c['param']} {c['op']} {v}"


def evaluate(rules: dict, params: dict[str, Any], objectives: dict[str, float] | None = None
             ) -> dict[str, Any]:
    objectives = objectives or {}
    wsum = sum(max(0.0, w) for w in objectives.values())
    out = []
    for name, s in rules["structures"].items():
        reasons, rejections, prefs_failed, missing = [], [], [], []
        for c in s["conditions"]:
            obs = params.get(c["param"])
            entry = {"id": c["id"], "rule": _describe(c), "reason": c["reason"],
                     "severity": c["severity"], "observed": obs,
                     **({"source": c["source"]} if c.get("source") else {})}
            if obs is None:
                missing.append({"param": c["param"], "severity": c["severity"],
                                "needed_for": c["id"], "rule": _describe(c)})
                continue
            try:
                ok = _test(c["op"], obs, c["value"])
            except TypeError:
                ok = False
                entry["note"] = "observed value has the wrong type for this rule"
            if ok:
                reasons.append(entry)
            elif c["severity"] == "required":
                rejections.append(entry)
            else:
                prefs_failed.append(entry)
        if rejections:
            status = "not_suitable"
        elif any(m["severity"] == "required" for m in missing):
            status = "insufficient_data"
        elif prefs_failed or missing:
            status = "conditionally_suitable"
        else:
            status = "suitable"
        align = (sum(max(0.0, w) * s.get("objectives", {}).get(o, 0.0)
                     for o, w in objectives.items()) / wsum) if wsum else None
        out.append({"structure": name, "label": s.get("label", name), "status": status,
                    "objective_alignment": round(align, 3) if align is not None else None,
                    "supporting_reasons": reasons, "rejection_explanations": rejections,
                    "preferred_conditions_not_met": prefs_failed,
                    "missing_parameters": missing,
                    "limitations": s.get("limitations", [])})
    out.sort(key=lambda r: (STATUS_ORDER[r["status"]], -(r["objective_alignment"] or 0),
                            r["structure"]))
    return {"alternatives": out,
            "suitable_alternatives": [r["structure"] for r in out
                                      if r["status"] in ("suitable", "conditionally_suitable")],
            "rule_set": {"kind": rules["kind"], "version": rules["version"],
                         "status": rules.get("status")},
            "banner": BANNER}


def require_valid(content: dict) -> None:
    errors = validate_structure_rules(content)
    if errors:
        raise ValidationAppError("Rule set is invalid", details=errors)
