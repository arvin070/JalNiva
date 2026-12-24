"""M25 preliminary BOQ engine: safe formula evaluation over reviewed design values and
sourced parameters. Nothing is assumed: an item whose inputs are missing is reported as
missing, never estimated."""

import ast
import math
from typing import Any

from app.core.exceptions import ValidationAppError

FUNCS = {"sqrt": math.sqrt, "min": min, "max": max, "abs": abs}
CONSTS = {"pi": math.pi}
_ALLOWED = (ast.Expression, ast.BinOp, ast.UnaryOp, ast.Constant, ast.Name, ast.Load,
            ast.Call, ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow, ast.USub, ast.UAdd,
            ast.Compare, ast.In, ast.NotIn, ast.Eq, ast.NotEq, ast.Tuple, ast.Gt, ast.Lt,
            ast.GtE, ast.LtE, ast.BoolOp, ast.And, ast.Or)


def names(expr: str) -> set[str]:
    tree = _parse(expr)
    return {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} - set(FUNCS) - set(CONSTS)


def _parse(expr: str) -> ast.Expression:
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as e:
        raise ValidationAppError(f"Invalid formula: {expr}") from e
    for n in ast.walk(tree):
        if not isinstance(n, _ALLOWED):
            raise ValidationAppError(f"Formula element not allowed: {type(n).__name__}")
        if isinstance(n, ast.Call) and not (isinstance(n.func, ast.Name) and n.func.id in FUNCS):
            raise ValidationAppError("Only sqrt, min, max and abs may be called")
    return tree


def evaluate(expr: str, env: dict[str, Any]) -> Any:
    code = compile(_parse(expr), "<boq>", "eval")
    return eval(code, {"__builtins__": {}}, {**FUNCS, **CONSTS, **env})  # noqa: S307 (AST-checked)


def validate_template(content: dict) -> list[str]:
    errs = [f"missing '{k}'" for k in ("kind", "version", "templates", "categories",
                                       "parameters", "notice") if k not in content]
    cats = set(content.get("categories", []))
    for st, items in content.get("templates", {}).items():
        codes = [i.get("code") for i in items]
        if len(codes) != len(set(codes)):
            errs.append(f"{st}: duplicate item codes")
        for i in items:
            if i.get("category") not in cats:
                errs.append(f"{st}/{i.get('code')}: unknown category")
            if not i.get("manual") and not i.get("formula"):
                errs.append(f"{st}/{i.get('code')}: formula or manual required")
            for key in ("formula", "when"):
                if i.get(key):
                    try:
                        _parse(i[key])
                    except ValidationAppError as e:
                        errs.append(f"{st}/{i.get('code')}: {e.message}")
    return errs


def design_env(rev_inputs: dict, rev_derived: dict) -> tuple[dict, dict]:
    """Values and their sources from a design revision (inputs + computed quantities)."""
    env, src = {}, {}
    for k, i in rev_inputs.items():
        if not isinstance(i.get("value"), list):
            env[k] = i["value"]
            src[k] = f"design input ({i['source']})"
    for k, d in rev_derived.items():
        if d.get("status") == "computed":
            env[k] = d["value"]
            src[k] = f"design calculation ({d.get('method')})"
    return env, src


UNVERIFIED_INPUT_SOURCES = ("gis_estimate", "engineer_judgement")


def compute(items: list[dict], env: dict, src: dict, params: dict[str, dict],
            rev_inputs: dict, rev_derived: dict | None = None) -> list[dict[str, Any]]:
    """params: name → {value, source}. Returns one row per template item."""
    full = dict(env)
    psrc = {}
    for k, p in params.items():
        full[k] = float(p["value"])
        psrc[k] = f"parameter ({p['source']})"
    rows = []
    for it in items:
        row = {"code": it["code"], "category": it["category"], "unit": it["unit"],
               "description": it["description"].format_map(_Safe(full)),
               "formula": it.get("formula"), "quantity": None, "inputs_used": {},
               "missing": [], "flags": [], "assumptions": list(it.get("assumptions", []))}
        if it.get("manual"):
            row["status"] = "manual_required"
            row["flags"].append("quantity must be entered manually")
            rows.append(row)
            continue
        if it.get("when"):
            need = names(it["when"])
            miss = sorted(need - full.keys())
            if miss:
                row.update(status="missing_input", missing=miss)
                rows.append(row)
                continue
            if not evaluate(it["when"], full):
                row["status"] = "not_applicable"
                row["flags"].append(f"not applicable: {it['when']}")
                rows.append(row)
                continue
        need = names(it["formula"])
        miss = sorted(need - full.keys())
        if miss:
            row.update(status="missing_input", missing=miss)
            rows.append(row)
            continue
        try:
            q = float(evaluate(it["formula"], full))
        except (ZeroDivisionError, ValueError) as e:
            row.update(status="invalid", flags=[f"formula error: {e}"])
            rows.append(row)
            continue
        row["quantity"] = round(q, 3)
        row["inputs_used"] = {n: {"value": full[n], "source": src.get(n) or psrc.get(n)}
                              for n in sorted(need)}
        row["status"] = "computed"
        base = set()
        for n in need:  # follow design calculations back to the inputs they used
            base |= set((rev_derived or {}).get(n, {}).get("inputs_used", [])) or {n}
        unv = sorted(n for n in base if n in rev_inputs
                     and rev_inputs[n].get("source") in UNVERIFIED_INPUT_SOURCES)
        if unv:
            row["flags"].append("uses inputs not from survey/testing: " + ", ".join(unv))
        if q < 0:
            row["flags"].append("negative quantity: check inputs")
        rows.append(row)
    return rows


class _Safe(dict):
    def __missing__(self, key):
        return f"{key}: not given"
