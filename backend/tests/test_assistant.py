"""M34 multi-agent assistant. Projects, sites and documents are SYNTHETIC test values."""

import pytest

from app.agents import verification as V
from app.assistant import embed as E
from app.assistant import nlu
from app.assistant.llm import LLM
from app.models.auth import Role
from app.models.documents import Letter

A = "/api/v1"


@pytest.mark.parametrize("q,intent,ents", [
    ("Find suitable check dam locations in this village.", "find_sites",
     {"structure_type": "check_dam", "village_reference": "this village"}),
    ("Suggest a conservation plan within Rs. 50 lakhs.", "budget_plan", {"amount_inr": 5e6}),
    ("Which sites involve private land?", "private_land", {}),
    ("Generate a permission letter for this project.", "draft_letter",
     {"letter_type": "administrative_approval_request"}),
    ("Compare these three sites.", "compare_sites", {}),
    ("Show the proposed 3D model.", "show_3d", {}),
    ("ரூ. 50 லட்சத்திற்குள் ஒரு நீர் சேமிப்பு திட்டத்தை பரிந்துரை செய்", "budget_plan",
     {"amount_inr": 5e6}),
    ("இந்த கிராமத்தில் தடுப்பணைக்கு பொருத்தமான இடங்களைக் கண்டுபிடி", "find_sites",
     {"structure_type": "check_dam"}),
    ("எந்த இடங்களில் தனியார் நிலம் உள்ளது?", "private_land", {}),
    ("Compare CD-0001 and pt-0002", "compare_sites", {"site_codes": ["CD-0001", "PT-0002"]}),
    ("Plan within 1.2 crore", "budget_plan", {"amount_inr": 1.2e7}),
])
def test_rule_router_english_and_tamil(q, intent, ents):
    p = nlu.parse(q)
    assert p.intent == intent
    assert p.language == ("ta" if any("\u0b80" <= ch <= "\u0bff" for ch in q) else "en")
    for k, v in ents.items():
        assert p.entities[k] == v


def test_embedder_is_deterministic_and_handles_tamil():
    a, b = E.embed("தடுப்பணை கட்டுமானம்"), E.embed("தடுப்பணை கட்டுமானம்")
    assert a == b and len(a) == E.DIM and abs(sum(x * x for x in a) - 1) < 1e-9
    near = sum(x * y for x, y in zip(E.embed("check dam on the stream"),
                                     E.embed("the stream check dam site"), strict=True))
    far = sum(x * y for x, y in zip(E.embed("check dam on the stream"),
                                    E.embed("budget sanction letter"), strict=True))
    assert near > far
    assert len(E.chunks("para one\n\n" + "x" * 2500, 900)) >= 3


def test_verifier_rejects_numbers_and_sites_not_in_facts():
    facts = {"results": [{"answer": {"gross_m3": 8680.3, "code": "CD-0001",
                                     "dependable_75pct": 35.0, "budget": 5e6,
                                     "label": "DEMONSTRATION"}}]}
    ok = V.verify("CD-0001 stores 8,680 m³; 75% dependable 35 mm; within ₹ 50,00,000 "
                  "(50 lakh). Demonstration data.", facts, [], [])
    assert ok["passed"], ok
    bad = V.verify("CD-0009 stores 12,345 m³.", facts, [], [])
    failed = {c["check"]: c["details"] for c in bad["checks"] if not c["passed"]}
    assert 12345.0 in failed["numbers traceable to tool output"]
    assert failed["site codes traceable to tool output"] == ["CD-0009"]
    assert "demonstration data disclosed" in failed


@pytest.fixture
def proj(make, api):
    org = make.org()
    admin_u, sv_u = make.user(org, Role.ADMINISTRATOR), make.user(org, Role.FIELD_SURVEYOR)
    admin = make.login(admin_u)
    pid = make.project(org, admin, code="KK-AI")["id"]
    api.post(f"{A}/projects/{pid}/members", headers=admin,
             json={"user_id": str(sv_u.id), "role": "field_surveyor"})
    site = make.candidate(pid, "check_dam", 77.3, 8.2, code="CD-0001")
    for title, folder, text in (
            ("Panchayat resolution (synthetic)", "09",
             b"The panchayat resolved to support the check dam (synthetic)."),
            ("Patta extract (synthetic)", "05", b"Survey number 12 zebrafinch owner (synthetic).")):
        r = api.post(f"{A}/projects/{pid}/documents", headers=admin,
                     files={"file": (f"{title}.txt", text)},
                     data={"title": title, "folder_code": folder})
        assert r.status_code == 201, r.text
    return {"pid": pid, "admin": admin, "sv": make.login(sv_u), "site": site}


def _ask(api, proj, who, query, **kw):
    r = api.post(f"{A}/projects/{proj['pid']}/assistant/ask", headers=proj[who],
                 json={"query": query, **kw})
    assert r.status_code == 200, r.text
    return r.json()


def test_agents_registry_permissions_and_history(api, db, proj):
    ag = api.get(f"{A}/assistant/agents", headers=proj["admin"]).json()
    names = {a["agent"] for a in ag["agents"]}
    assert ag["count"] == 12 and ag["orchestrator"]["kind"] == "LangGraph state graph"
    assert {"geospatial", "hydrology", "site_selection", "environmental_risk", "land_legal",
            "engineering_design", "modelling_3d", "cost_optimization", "execution_planning",
            "documentation", "verification"} == names
    tools = {t["name"]: t for a in ag["agents"] for t in a["tools"]}
    assert tools["draft_letter"]["writes"] and tools["draft_letter"]["permission"] == \
        "letter:draft"
    assert ag["llm"]["provider"] == "none" and ag["llm"]["available"] is False

    # actions need an explicit request, and the permission
    q = "Generate a permission letter for site CD-0001"
    r = _ask(api, proj, "admin", q)
    assert r["message"]["output"]["actions_taken"] == [] and "actions allowed" in \
        r["message"]["content"]
    r = _ask(api, proj, "sv", q, allow_actions=True)
    assert r["message"]["output"]["actions_taken"] == []
    assert "letter:draft" in r["message"]["content"]
    sv_conv = r["conversation_id"]
    first = _ask(api, proj, "admin", "help")["conversation_id"]
    r = _ask(api, proj, "admin", q, allow_actions=True, conversation_id=first)
    assert r["message"]["output"]["actions_taken"] == ["documentation.draft_letter"]
    x = db.query(Letter).filter(Letter.project_id == proj["pid"]).one()
    assert x.status == "draft" and x.candidate_site_id == proj["site"].id

    # every answer is verified and traced; conversations are private to their owner
    out = r["message"]["output"]
    assert out["verification"]["passed"]
    nodes = [t["node"] for t in r["message"]["trace"]]
    assert nodes[:3] == ["understand", "plan", "authorise"] and nodes[-1] == "verify"
    convs = api.get(f"{A}/projects/{proj['pid']}/assistant/conversations",
                    headers=proj["admin"]).json()
    assert first in {c["id"] for c in convs} and sv_conv not in {c["id"] for c in convs}
    hist = api.get(f"{A}/projects/{proj['pid']}/assistant/conversations/{first}",
                   headers=proj["admin"]).json()["messages"]
    assert [m["role"] for m in hist] == ["user", "assistant", "user", "assistant"]
    assert api.get(f"{A}/projects/{proj['pid']}/assistant/conversations/{first}",
                   headers=proj["sv"]).status_code == 404


def test_retrieval_respects_document_access(api, proj):
    r = _ask(api, proj, "admin", "Search the documents for zebrafinch")
    assert any("zebrafinch" in h["text"] for h in r["message"]["output"]["retrieval"])
    r = _ask(api, proj, "sv", "Search the documents for zebrafinch")
    assert not any("zebrafinch" in h["text"] for h in r["message"]["output"]["retrieval"])
    assert "zebrafinch" not in r["message"]["content"]
    s = api.get(f"{A}/projects/{proj['pid']}/assistant/search", headers=proj["sv"],
                params={"q": "panchayat resolution check dam"}).json()
    assert s["results"] and s["results"][0]["title"].startswith("Panchayat")


def test_llm_rephrase_is_discarded_when_it_invents_facts(api, proj, monkeypatch):
    monkeypatch.setattr(LLM, "enabled", property(lambda self: True))
    monkeypatch.setattr(LLM, "classify", lambda self, q, intents: None)
    monkeypatch.setattr(LLM, "rephrase", lambda self, *a: "There are 999 approved check dams.")
    r = _ask(api, proj, "admin", "What does the panchayat resolution say?")
    m = r["message"]
    assert m["output"]["llm"] == {"used": True, "accepted": False, "rejected_because": [
        "numbers traceable to tool output"]}
    assert "999" not in m["content"] and m["output"]["verification"]["passed"]
    monkeypatch.setattr(LLM, "rephrase",
                        lambda self, q, lang, facts, draft: "Summary: " + draft)
    r = _ask(api, proj, "admin", "What does the panchayat resolution say?")
    assert r["message"]["output"]["llm"]["accepted"] is True
    assert r["message"]["content"].startswith("Summary: ")
