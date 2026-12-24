"""M30 letter drafts. Every reference, office and designation is a SYNTHETIC test value."""

import io

import pytest

from app.letters import export as lx
from app.letters import service as svc
from app.models.auth import Role
from app.models.project import Project
from app.rules import engine
from tests.test_water_storage import env  # noqa: F401

A = "/api/v1"
TPL = engine.builtin_versions("letter_template")["2026.1"]


def test_templates_valid_and_indian_grouping():
    assert svc.validate_templates(TPL) == []
    assert svc.inr(1234567) == "₹ 12,34,567" and svc.inr(950) == "₹ 950"
    assert svc.inr(100000) == "₹ 1,00,000"
    assert set(TPL["types"]) == {"site_inspection_request", "land_verification_request",
                                 "administrative_approval_request", "technical_review_request",
                                 "environmental_review_request", "noc_application",
                                 "budget_sanction_request", "interdepartmental"}


def _render(lang, F, ltype="technical_review_request"):
    return svc.render(TPL, ltype, lang, F, {}, [])


def test_missing_is_marked_never_invented():
    F = {"project_name": svc._f("P", "x", "recorded"),
         "storage_m3": svc._f("1,000 m³", "M21", "unverified")}
    out = _render("en", F)
    txt = " ".join(s["text"] for p in out["blocks"]["body"] for s in p)
    assert "[MISSING: estimated cost]" in txt and "1,000 m³ [TO VERIFY]" in txt
    assert "estimated_cost" in out["missing_fields"] and out["unverified_fields"] == [
        "storage_m3"]
    assert {"reference_number", "sender_designation"} <= set(out["missing_fields"])
    ta = _render("ta", F)
    t2 = " ".join(s["text"] for p in ta["blocks"]["body"] for s in p)
    assert "[விவரம் இல்லை: மதிப்பீட்டுத் தொகை]" in t2 and "[சரிபார்க்க வேண்டும்]" in t2
    assert ta["blocks"]["labels"]["subject"] == "பொருள்"


@pytest.mark.parametrize("lang", ["en", "ta"])
def test_docx_and_pdf_exports(lang):
    if lang == "ta" and not lx.find_font("NotoSansTamil-Regular.ttf"):
        pytest.skip("Noto Sans Tamil not installed")
    out = _render(lang, {"project_name": svc._f("Synthetic project", "x", "recorded")})
    letter = {"language": lang, "status": "draft", "title": "t", "content": out}
    import docx
    d = docx.Document(io.BytesIO(lx.to_docx(letter)))
    head = d.sections[0].header.paragraphs[0].text
    assert ("DRAFT" in head) if lang == "en" else ("வரைவு" in head)
    body = "\n".join(p.text for p in d.paragraphs)
    assert ("MISSING" if lang == "en" else "விவரம் இல்லை") in body
    assert "not reproduced by the system" in body or "உருவாக்கப்படுவதில்லை" in body
    pdf = lx.to_pdf(letter)
    assert pdf[:5] == b"%PDF-"
    signed = lx.to_docx({**letter, "status": "authorized"})
    h2 = docx.Document(io.BytesIO(signed)).sections[0].header.paragraphs[0].text
    assert "UNSIGNED" in h2 or "கையொப்பமிடப்படாத" in h2


HEAD = {"reference_number": "SYN/2027/1", "letter_date": "05.01.2027",
        "sender_designation": "Assistant Engineer (synthetic)",
        "sender_office": "Synthetic sub-division office",
        "recipient_designation": "Executive Engineer (synthetic)",
        "recipient_office": "Synthetic division office"}


def test_letter_workflow_api_and_agent(api, db, make, env):  # noqa: F811
    pid, h, eng = env["pid"], env["h"], env["eng"]
    dam = str(env["dam"].id)
    org = db.get(Project, pid).organization_id
    from app.models.auth import Organization
    do = make.login(make.user(db.get(Organization, org), Role.DISTRICT_OFFICER))
    tpl = api.get(f"{A}/projects/{pid}/letters/templates", headers=eng).json()
    assert tpl["template"]["status"] == "provisional_default"
    # a site letter built from records: what is unknown is marked, not invented
    r = api.post(f"{A}/projects/{pid}/letters", headers=eng, json={
        "letter_type": "administrative_approval_request", "language": "en",
        "candidate_id": dam, "inputs": {"reference_number": "SYN/1"}})
    assert r.status_code == 201, r.text
    x = r.json()
    miss = set(x["missing_information"]["fields"])
    assert {"estimated_cost", "letter_date", "village"} <= miss  # no M26 / boundary layer
    assert "design_summary" not in miss  # the reviewed design gives the dimensions
    assert x["fields"]["design_summary"]["state"] == "verified"
    assert "crest length 10 m" in x["fields"]["design_summary"]["value"]
    assert x["fields"]["site_code"]["value"] == "CD-0001"
    assert {a["doc_type"] for a in x["missing_information"]["annexures"]} == {
        "project_summary", "design", "cost_boq", "permission"}
    lid = x["id"]
    assert api.post(f"{A}/projects/{pid}/letters/{lid}/submit", headers=eng).status_code == 200
    rv = api.post(f"{A}/projects/{pid}/letters/{lid}/review", headers=h,
                  json={"decision": "reviewed", "notes": "synthetic review"})
    assert rv.status_code == 422 and "Missing information" in rv.text
    ta = api.post(f"{A}/projects/{pid}/letters", headers=eng, json={
        "letter_type": "site_inspection_request", "language": "ta", "candidate_id": dam,
        "inputs": {**HEAD, "village": "Synthetic village"}}).json()
    assert ta["fields"]["structure_label"]["value"] == "தடுப்பணை"
    assert ta["fields"]["village"]["state"] == "entered"
    pdf = api.get(f"{A}/projects/{pid}/letters/{ta['id']}/export.pdf", headers=h)
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    dx = api.get(f"{A}/projects/{pid}/letters/{ta['id']}/export.docx", headers=h)
    assert dx.status_code == 200 and dx.content[:2] == b"PK"

    # full workflow on an interdepartmental letter with every field supplied
    full = api.post(f"{A}/projects/{pid}/letters", headers=eng, json={
        "letter_type": "interdepartmental", "language": "en", "inputs": {
            **HEAD, "subject_text": "Sharing of survey data (synthetic)",
            "message_text": "Synthetic message body.",
            "requested_action_text": "Please share the data.",
            "copy_to": ["Synthetic file copy"]}}).json()
    assert full["missing_information"]["fields"] == [] and full["ready_for_authorisation"]
    fid = full["id"]
    base = f"{A}/projects/{pid}/letters/{fid}"
    assert api.post(f"{base}/authorize", headers=do, json={
        "officer_designation": "District Officer (synthetic)"}).status_code == 422
    api.post(f"{base}/submit", headers=eng)
    assert api.post(f"{base}/review", headers=eng, json={
        "decision": "reviewed", "notes": "own letter"}).status_code == 403
    assert api.post(f"{base}/review", headers=h, json={
        "decision": "reviewed", "notes": "checked (synthetic)"}).status_code == 200
    assert api.post(f"{base}/authorize", headers=eng, json={
        "officer_designation": "x (synthetic)"}).status_code == 403  # no letter:authorize
    au = api.post(f"{base}/authorize", headers=do, json={
        "officer_designation": "District Officer (synthetic)",
        "authorization_reference": "file note 3 (synthetic)"})
    assert au.status_code == 200 and au.json()["status"] == "authorized"
    assert "not by the system" in au.json()["authorization"]["statement"]
    assert api.put(base, headers=eng, json={"inputs": {"letter_date": "06.01.2027"}}
                   ).status_code == 422  # authorised text is frozen
    ex = api.get(f"{base}/export.docx", headers=h)
    import docx
    assert "UNSIGNED" in docx.Document(io.BytesIO(ex.content)).sections[0].header.paragraphs[
        0].text
    sent = api.post(f"{base}/dispatch", headers=eng, json={
        "dispatch_number": "D-12 (synthetic)", "dispatch_date": "2027-01-07",
        "mode": "post"}).json()
    assert sent["status"] == "sent" and sent["document_id"]
    doc = api.get(f"{A}/projects/{pid}/documents/{sent['document_id']}", headers=h).json()
    assert doc["folder"] == "10 Official Correspondence"
    assert doc["current"]["file_name"].endswith(".pdf")

    ag = f"{A}/projects/{pid}/agents/documentation"
    tools = {t["name"] for t in api.get(ag, headers=eng).json()["tools"]}
    assert tools == {"letter_missing_information", "suggest_annexures", "search_documents",
                     "package_status", "letter_status", "draft_letter"}  # draft_letter added in M34
    mi = api.post(ag, headers=eng, json={"tool": "letter_missing_information",
                                         "arguments": {"letter_id": lid}}).json()
    assert "estimated_cost" in mi["answer"]["missing"] and mi["answer"]["why"][
        "estimated_cost"].startswith("no cost estimate")
    st = api.post(ag, headers=eng, json={"tool": "letter_status",
                                         "arguments": {"letter_id": fid}}).json()
    assert st["answer"]["next_step"] == "none"
    sg = api.post(ag, headers=eng, json={"tool": "suggest_annexures", "arguments": {
        "letter_type": "site_inspection_request"}}).json()
    assert set(sg["answer"]["missing_types"]) == {"gis_map", "field_survey", "design"}
