"""Rule-based understanding of English and Tamil questions (the non-LLM path).

Deterministic: language from script, entities by pattern (site codes, rupee amounts in
lakh/crore, structure types, letter types), and intent by weighted keywords. The Tamil
vocabulary is a provisional list and should be reviewed by Tamil-speaking officers.
"""

import re
from dataclasses import dataclass, field
from typing import Any

INTENTS: dict[str, str] = {
    "find_sites": "find or list suitable candidate sites (optionally a structure type / village)",
    "budget_plan": "suggest a portfolio / conservation plan within a budget",
    "private_land": "which sites involve private, mixed or unknown land ownership",
    "draft_letter": "generate or draft an official letter",
    "compare_sites": "compare specific candidate sites",
    "show_3d": "show or describe the 3D model of a site",
    "hydrology": "rainfall, runoff, watershed water availability, storage or recharge",
    "geospatial": "map layers, counts of features, watersheds, datasets",
    "environment": "environmental or hazard risks of sites",
    "permissions": "status of government permissions / approvals",
    "schedule": "execution schedule, critical path, maintenance",
    "design": "engineering design, dimensions, BOQ, cost of a design",
    "documents": "what project documents say (search the documents)",
    "help": "what the assistant can do",
}

STRUCTURES = {
    "check_dam": ["check dam", "checkdam", "check-dam", "weir", "தடுப்பணை", "தடுப்பு அணை"],
    "farm_pond": ["farm pond", "pond", "பண்ணைக் குட்டை", "பண்ணை குட்டை", "குட்டை"],
    "percolation_tank": ["percolation tank", "percolation", "கசிவுநீர்க் குட்டை", "கசிவு நீர்"],
    "recharge_structure": ["recharge structure", "recharge shaft", "recharge pit", "recharge",
                           "செறிவூட்டும்", "செறிவூட்டல்"],
}

KEYWORDS: dict[str, list[tuple[str, float]]] = {
    "find_sites": [("find", 1), ("suitable", 1.5), ("location", 1), ("locations", 1), ("where", .5),
                   ("candidate", 1), ("best site", 1.5), ("top site", 1.5), ("இடம்", 1.5),
                   ("இடங்கள்", 1.5), ("பொருத்தமான", 1.5), ("கண்டுபிடி", 1)],
    "budget_plan": [("budget", 2), ("within", 1), ("lakh", 2), ("crore", 2), ("rs", .5),
                    ("₹", 1), ("plan", .5), ("conservation plan", 2), ("portfolio", 2),
                    ("லட்ச", 2), ("கோடி", 2), ("நிதி", 1.5), ("திட்ட", .5), ("பரிந்துரை", 1)],
    "private_land": [("private land", 3), ("private", 2), ("ownership", 2), ("land owner", 2),
                     ("patta", 1.5), ("தனியார்", 3), ("நில உரிமை", 2.5), ("பட்டா", 1.5)],
    "draft_letter": [("letter", 3), ("draft", 1), ("generate", .5), ("write", .5),
                     ("கடிதம்", 3), ("கடிதத்தை", 3), ("வரைவு", 1)],
    "compare_sites": [("compare", 3), ("comparison", 3), ("versus", 2), (" vs ", 2),
                      ("ஒப்பிடு", 3), ("ஒப்பீடு", 3)],
    "show_3d": [("3d", 3), ("3-d", 3), ("model", 1), ("visual", 1), ("முப்பரிமாண", 3),
                ("மாதிரி", 1)],
    "hydrology": [("runoff", 2.5), ("rainfall", 2.5), ("rain", 1.5), ("water availability", 2),
                  ("storage", 1.5), ("recharge volume", 2), ("hydrolog", 2), ("மழை", 2.5),
                  ("நீரோட்டம்", 2.5), ("நீர் இருப்பு", 2)],
    "geospatial": [("layer", 2), ("layers", 2), ("how many", 1), ("map", 1), ("watershed", 1.5),
                   ("dataset", 2), ("அடுக்கு", 2), ("வரைபடம்", 1.5), ("நீர்வடிப்பகுதி", 2)],
    "environment": [("environment", 2.5), ("risk", 2), ("hazard", 2.5), ("forest", 2),
                    ("flood", 2), ("சுற்றுச்சூழல்", 2.5), ("அபாயம்", 2), ("வெள்ள", 2), ("காடு", 2)],
    "permissions": [("permission status", 3), ("approval", 2), ("noc", 2), ("clearance", 1.5),
                    ("permit", 2), ("அனுமதி", 2), ("ஒப்புதல்", 2)],
    "schedule": [("schedule", 2.5), ("critical path", 3), ("timeline", 2), ("when", .5),
                 ("maintenance", 2), ("gantt", 2), ("அட்டவணை", 2.5), ("பராமரிப்பு", 2)],
    "design": [("design", 2), ("dimension", 2), ("boq", 2.5), ("quantity", 1.5), ("cost", 1.5),
               ("estimate", 1), ("வடிவமைப்பு", 2.5), ("செலவு", 2), ("மதிப்பீடு", 1.5)],
    "documents": [("document", 2), ("documents", 2), ("say", 1), ("resolution", 1.5),
                  ("report says", 2), ("ஆவணம்", 2), ("ஆவணங்கள்", 2), ("தீர்மானம்", 1.5)],
    "help": [("help", 2), ("what can you", 3), ("உதவி", 2)],
}
SITE_CODE = re.compile(r"\b([A-Z]{2})-?(\d{4})\b", re.IGNORECASE)
# Tamil words inflect ("லட்சத்திற்குள்" = within ... lakh), so Tamil units match by stem.
AMOUNT = re.compile(
    r"(?:rs\.?|inr|₹|ரூ\.?)?\s*([\d][\d,]*(?:\.\d+)?)\s*"
    r"(lakhs?|lacs?|crores?|cr\b|லட்ச[\u0b80-\u0bff]*|இலட்ச[\u0b80-\u0bff]*|கோடி[\u0b80-\u0bff]*)?",
    re.IGNORECASE)
LETTER_TYPES = {
    "site_inspection_request": ["inspection", "ஆய்வு"],
    "land_verification_request": ["land verification", "நில சரிபார்ப்பு"],
    "technical_review_request": ["technical review", "தொழில்நுட்ப"],
    "environmental_review_request": ["environmental review", "சுற்றுச்சூழல்"],
    "noc_application": ["noc", "no objection", "தடையின்மை"],
    "budget_sanction_request": ["budget sanction", "sanction", "நிதி ஒப்புதல்"],
    "administrative_approval_request": ["permission", "approval", "அனுமதி", "ஒப்புதல்"],
}


@dataclass
class Parsed:
    language: str
    intent: str
    confidence: float
    scores: dict[str, float]
    entities: dict[str, Any] = field(default_factory=dict)


def language(text: str) -> str:
    tamil = sum(1 for ch in text if "\u0b80" <= ch <= "\u0bff")
    letters = sum(1 for ch in text if ch.isalpha())
    return "ta" if letters and tamil / letters > 0.3 else "en"


def amount_inr(text: str) -> float | None:
    best = None
    budget_words = any(w in text.lower() for w in ("budget", "rupee", "நிதி", "ரூபாய்"))
    for m in AMOUNT.finditer(text):
        num, unit = m.group(1), (m.group(2) or "").lower()
        has_currency = bool(re.match(r"\s*(rs|inr|₹|ரூ)", m.group(0), re.IGNORECASE))
        plain_ok = budget_words and float(num.replace(",", "") or 0) >= 10000
        if not unit and not has_currency and not plain_ok:
            continue
        try:
            v = float(num.replace(",", ""))
        except ValueError:
            continue
        if unit.startswith(("lakh", "lac", "லட்ச", "இலட்ச")):
            v *= 1e5
        elif unit.startswith(("crore", "cr", "கோடி")):
            v *= 1e7
        best = v if best is None else max(best, v)
    return best


def structure(text: str) -> str | None:
    t = text.lower()
    for key, words in STRUCTURES.items():
        if any(w in t for w in words):
            return key
    return None


def letter_type(text: str) -> str | None:
    t = text.lower()
    for key, words in LETTER_TYPES.items():
        if any(w in t for w in words):
            return key
    return None


def parse(text: str) -> Parsed:
    t = f" {text.lower()} "
    scores = {k: round(sum(w for kw, w in kws if kw in t), 2) for k, kws in KEYWORDS.items()}
    ents: dict[str, Any] = {}
    codes = [f"{a.upper()}-{b}" for a, b in SITE_CODE.findall(text)]
    if codes:
        ents["site_codes"] = list(dict.fromkeys(codes))
    if (amt := amount_inr(text)) is not None:
        ents["amount_inr"] = amt
        scores["budget_plan"] += 2
    if (st := structure(text)) is not None:
        ents["structure_type"] = st
        scores["find_sites"] += 0.5
    if (lt := letter_type(text)) is not None:
        ents["letter_type"] = lt
    if len(codes) >= 2:
        scores["compare_sites"] += 1.5
    if "this village" in t or "இந்த கிராம" in t:
        ents["village_reference"] = "this village"
    top = max(scores.items(), key=lambda kv: (kv[1], kv[0] == "find_sites"))
    total = sum(v for v in scores.values() if v > 0) or 1.0
    intent = top[0] if top[1] > 0 else "help"
    return Parsed(language(text), intent, round(top[1] / total, 2) if top[1] else 0.0, scores,
                  ents)
