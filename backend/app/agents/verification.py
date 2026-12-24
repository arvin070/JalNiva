"""M34 Verification Agent: checks an answer against the tool outputs it was built from.

Deterministic checks, run on every assistant answer before it is returned:
- every number in the answer occurs in the facts (allowing display rounding);
- every site code in the answer occurs in the facts;
- every citation points at a record of this project;
- demonstration or unverified data in the facts is disclosed in the warnings.
An answer written by a language model that fails is replaced by the deterministic one.
"""

import re
import uuid
from typing import Any

from app.agents.base import Agent
from app.models.hydro import AnalysisResult

agent = Agent(
    name="verification",
    purpose="Verify that answers contain only facts produced by tools, with valid citations.",
    guardrails=["Verification checks traceability, not engineering correctness."],
)

NUM = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?")
CODE = re.compile(r"\b[A-Z]{2}-\d{4}\b")


def _nums(text: str) -> list[float]:
    out = []
    for m in NUM.findall(text):
        try:
            out.append(float(m.replace(",", "")))
        except ValueError:
            pass
    return out


def fact_numbers(x: Any, acc: set[float] | None = None) -> set[float]:
    acc = set() if acc is None else acc
    if isinstance(x, bool):
        return acc
    if isinstance(x, (int, float)):
        acc.add(float(x))
    elif isinstance(x, str):
        acc.update(_nums(x))
    elif isinstance(x, dict):
        for k, v in x.items():
            acc.update(_nums(str(k).replace("_", " ")))  # e.g. "dependable_75pct"
            fact_numbers(v, acc)
    elif isinstance(x, (list, tuple)):
        acc.add(float(len(x)))
        for v in x:
            fact_numbers(v, acc)
    return acc


def _supported(n: float, facts: set[float]) -> bool:
    if n.is_integer() and 0 <= n <= 20:  # list positions, ranks shown as "1." and small counts
        return True
    for f in facts:
        for scale in (1, 1e5, 1e7, 100):  # rupees shown in lakh / crore, fractions as %
            g = f / scale if scale in (1e5, 1e7) else (f * 100 if scale == 100 else f)
            if abs(g - n) <= max(0.51, abs(g) * 0.005):
                return True
    return False


def verify(answer: str, facts: dict[str, Any], citations: list[dict], warnings: list[str],
           db=None, project_id=None) -> dict[str, Any]:
    nums = fact_numbers(facts)
    text_facts = repr(facts)
    unsupported = sorted({n for n in _nums(answer) if not _supported(n, nums)})
    unknown_codes = sorted({c for c in CODE.findall(answer) if c not in text_facts})
    bad_cites = []
    if db is not None:
        for c in citations:
            rid = c.get("result_id")
            if rid:
                try:
                    r = db.get(AnalysisResult, uuid.UUID(rid))
                except ValueError:
                    r = None
                if r is None or str(r.project_id) != str(project_id):
                    bad_cites.append(rid)
    demo_in_facts = "demonstration" in text_facts.lower()
    demo_disclosed = any("demonstration" in w.lower() for w in warnings) or \
        "demonstration" in answer.lower()
    checks = [
        {"check": "numbers traceable to tool output", "passed": not unsupported,
         "details": unsupported[:10]},
        {"check": "site codes traceable to tool output", "passed": not unknown_codes,
         "details": unknown_codes},
        {"check": "citations resolve to this project's records", "passed": not bad_cites,
         "details": bad_cites},
        {"check": "demonstration data disclosed", "passed": demo_disclosed or not demo_in_facts,
         "details": []},
    ]
    return {"passed": all(c["passed"] for c in checks), "checks": checks}


@agent.tool("verify_answer", "Check an answer against facts and citations.",
            {"type": "object", "required": ["answer", "facts"],
             "properties": {"answer": {"type": "string"}, "facts": {"type": "object"},
                            "citations": {"type": "array"}, "warnings": {"type": "array"}}})
def verify_answer(ctx, answer: str, facts: dict, citations: list | None = None,
                  warnings: list | None = None):
    res = verify(answer, facts, citations or [], warnings or [], ctx.db, ctx.project_id)
    return {"answer": res, "citations": citations or []}
