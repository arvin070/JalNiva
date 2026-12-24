"""M31 permission workflow. Every reference, office, date and file is a SYNTHETIC value."""

from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import select, text

from app.models.auth import AuditLog, Role
from app.models.documents import DocumentVersion
from app.permits import workflow as wf
from app.services.ingest import store_for

A = "/api/v1"
TODAY = date.today().isoformat()
SYN = "synthetic test value"


def test_transitions_are_explicit():
    assert wf.check("submit_for_review", "preparing")[0] == "internal_review"
    assert wf.check("verify_decision", "decision_recorded")[1].value == "compliance:verify"
    with pytest.raises(ValueError, match="not possible"):
        wf.check("record_decision", "preparing")
    with pytest.raises(ValueError, match="Unknown"):
        wf.check("approve_everything", "preparing")
    # a decision can only become official through verification
    assert [a for a, (_, to, _) in wf.TRANSITIONS.items() if to == "decision_verified"] == [
        "verify_decision"]


def test_hash_chain_detects_tampering():
    at = datetime(2027, 1, 1, tzinfo=UTC)
    evs, prev = [], "0" * 64
    for i, act in enumerate(["opened", "remark", "submit_for_review"], start=1):
        body = wf.event_body("c1", i, act, None, "preparing", None, at, {"n": i})
        h = wf.chain_hash(prev, body)
        evs.append({"case_id": "c1", "seq": i, "action": act, "from_stage": None,
                    "to_stage": "preparing", "actor_id": None, "occurred_at": at,
                    "payload": {"n": i}, "prev_hash": prev, "hash": h})
        prev = h
    assert wf.verify_chain(evs)["intact"]
    evs[1]["payload"] = {"n": 99}
    bad = wf.verify_chain(evs)
    assert not bad["intact"] and bad["broken_at_seq"] == 2


@pytest.fixture
def ws(make, api):
    org = make.org()
    admin_u = make.user(org, Role.ADMINISTRATOR)
    e1_u, e2_u = make.user(org, Role.CIVIL_ENGINEER), make.user(org, Role.CIVIL_ENGINEER)
    sv_u = make.user(org, Role.FIELD_SURVEYOR)
    admin = make.login(admin_u)
    pid = make.project(org, admin, code="KK-PERMIT")["id"]
    for u, role in ((e1_u, "civil_engineer"), (e2_u, "civil_engineer"),
                    (sv_u, "field_surveyor")):
        assert api.post(f"{A}/projects/{pid}/members", headers=admin,
                        json={"user_id": str(u.id), "role": role}).status_code in (200, 201)
    return {"pid": pid, "admin": admin, "e1": make.login(e1_u), "e2": make.login(e2_u),
            "sv": make.login(sv_u), "e1_id": str(e1_u.id), "e2_id": str(e2_u.id),
            "base": f"{A}/projects/{pid}"}


def _open(api, ws, rule):
    r = api.post(f"{ws['base']}/permit-cases", headers=ws["e1"], json={
        "rule_id": rule, "note": f"applies project-wide ({SYN})"})
    assert r.status_code == 201, r.text
    return r.json()


def _act(api, ws, cid, who, **body):
    return api.post(f"{ws['base']}/permit-cases/{cid}/actions", headers=ws[who], json=body)


def _upload_doc(api, ws, name, content):
    r = api.post(f"{ws['base']}/documents", headers=ws["e1"],
                 files={"file": (name, content, "text/plain")},
                 data={"title": name, "folder_code": "12"})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def test_permit_workflow_end_to_end(api, db, ws, settings):
    base = ws["base"]
    pan, mg = _open(api, ws, "TN-PANCHAYAT"), _open(api, ws, "TN-RD-MGNREGS")
    assert [d["rule_id"] for d in mg["dependencies"]] == ["TN-PANCHAYAT"]
    assert pan["official_status"]["status"] == "no_official_decision_on_record"
    assert api.post(f"{base}/permit-cases", headers=ws["e1"],
                    json={"rule_id": "TN-PANCHAYAT", "note": SYN}).status_code == 409
    P, M = pan["id"], mg["id"]

    # surveyors may remark but not run the workflow
    assert _act(api, ws, P, "sv", action="remark", remarks="site visited (synthetic)"
                ).status_code == 200
    assert _act(api, ws, P, "sv", action="submit_for_review").status_code == 403

    # document preparation: missing documents block internal review
    r = _act(api, ws, P, "e1", action="submit_for_review")
    assert r.status_code == 422 and "panchayat-resolution" in r.text
    up = api.post(f"{base}/permit-cases/{P}/evidence", headers=ws["e1"],
                  files={"file": ("resolution.txt", b"Synthetic panchayat resolution")},
                  data={"purpose": "required_document",
                        "requirement_id": "panchayat-resolution"})
    assert up.status_code == 201, up.text
    case = up.json()["case"]
    assert case["internal_stage"] == "preparing" and case["missing_documents"] == []
    assert _act(api, ws, P, "e1", action="submit_for_review").status_code == 200

    # internal review by a different person, and only the assigned reviewer
    assert _act(api, ws, P, "e1", action="approve_internal").status_code == 403
    assert _act(api, ws, P, "admin", action="assign", reviewer_id=ws["e2_id"],
                assignee_id=ws["e1_id"]).status_code == 200
    assert _act(api, ws, P, "admin", action="approve_internal").status_code == 403
    assert _act(api, ws, P, "e2", action="return_internal").status_code == 422  # remarks
    assert _act(api, ws, P, "e2", action="return_internal",
                remarks="add the meeting date").json()["internal_stage"] == "returned"
    _act(api, ws, P, "e1", action="submit_for_review")
    assert _act(api, ws, P, "e2", action="approve_internal").json()[
        "internal_stage"] == "ready_to_submit"

    # submission, objection, resubmission
    future = (date.today() + timedelta(days=3)).isoformat()
    assert _act(api, ws, P, "e1", action="record_submission", submitted_on=future,
                reference="X").status_code == 422
    assert _act(api, ws, P, "e1", action="record_submission", submitted_on=TODAY,
                reference="Inward 12/2027 (synthetic)", response_due_on=future
                ).status_code == 422  # a deadline needs its source
    s = _act(api, ws, P, "e1", action="record_submission", submitted_on=TODAY,
             reference="Inward 12/2027 (synthetic)", response_due_on=future,
             deadline_source="office said 3 days (synthetic)").json()
    assert s["internal_stage"] == "submitted" and s["cycle"] == 1
    assert s["submission"]["acknowledgement"].startswith("reference only")
    assert s["official_status"]["status"] == "no_official_decision_on_record"
    o = _act(api, ws, P, "e1", action="record_objection", received_on=TODAY,
             reference="Objection 3 (synthetic)", summary="map scale missing").json()
    assert o["internal_stage"] == "objection" and o["objection"]["summary"]
    rs = _act(api, ws, P, "e1", action="record_resubmission", submitted_on=TODAY,
              reference="Inward 15/2027 (synthetic)", summary="map re-drawn").json()
    assert rs["internal_stage"] == "submitted" and rs["cycle"] == 2 and rs["objection"] is None

    # decision: needs an order document; then a different officer verifies the evidence
    dec = {"action": "record_decision", "outcome": "granted",
           "order_reference": "Resolution 7/2027 (synthetic)", "order_date": TODAY,
           "issuing_officer_designation": "Panchayat President (synthetic)"}
    assert _act(api, ws, P, "e1", **dec).status_code == 422
    doc = _upload_doc(api, ws, "order.txt", b"Synthetic order text")
    d = _act(api, ws, P, "e1", **dec, evidence=[{"document_id": doc}]).json()
    assert d["internal_stage"] == "decision_recorded"
    assert d["official_status"]["status"] == "recorded_decision_awaiting_verification"
    assert _act(api, ws, P, "e1", action="verify_decision",
                officer_designation="x (synthetic)").status_code == 403
    # tampered evidence cannot be verified
    v = db.scalar(select(DocumentVersion).where(DocumentVersion.document_id == doc))
    path = store_for(settings).resolve(v.storage_uri)
    original = path.read_bytes()
    path.write_bytes(b"altered")
    bad = _act(api, ws, P, "admin", action="verify_decision",
               officer_designation="Block Development Officer (synthetic)")
    assert bad.status_code == 422 and "MISMATCH" in bad.text
    path.write_bytes(original)
    ok = _act(api, ws, P, "admin", action="verify_decision",
              officer_designation="Block Development Officer (synthetic)").json()
    assert ok["internal_stage"] == "decision_verified"
    assert ok["official_status"]["status"] == "granted"
    assert ok["official_status"]["order_reference"] == "Resolution 7/2027 (synthetic)"
    m18 = api.get(f"{base}/permissions/records", headers=ws["admin"]).json()
    assert [x["status"] for x in m18["verifications"] if x["rule_id"] == "TN-PANCHAYAT"] == [
        "verified_obtained"]
    deps = api.get(f"{base}/permit-cases/{M}", headers=ws["e1"]).json()["dependencies"]
    assert deps[0]["status"] == "satisfied" and deps[0]["case_id"] == P

    # immutable history with an intact hash chain; the database refuses edits
    h = api.get(f"{base}/permit-cases/{P}/history", headers=ws["sv"]).json()
    assert h["chain"]["intact"] and h["events"][0]["action"] == "opened"
    assert [e["action"] for e in h["events"]].count("record_submission") == 1
    with pytest.raises(Exception, match="append-only"):
        db.execute(text("UPDATE permit_events SET action='x' WHERE case_id=:c"), {"c": P})
        db.commit()
    db.rollback()
    with pytest.raises(Exception, match="append-only"):
        db.execute(text("DELETE FROM permit_evidence WHERE case_id=:c"), {"c": P})
        db.commit()
    db.rollback()
    assert db.scalar(select(AuditLog.id).where(AuditLog.action == "permits.verify_decision"))

    # reopening withdraws the official status and blocks M18 consumers again
    assert _act(api, ws, P, "admin", action="reopen", remarks="order recalled",
                reference="Letter 9 (synthetic)").status_code == 422  # designation
    ro = _act(api, ws, P, "admin", action="reopen", remarks="order recalled",
              reference="Letter 9 (synthetic)", officer_designation="BDO (synthetic)").json()
    assert ro["internal_stage"] == "submitted"
    assert ro["official_status"]["status"] == "no_official_decision_on_record"
    m18 = api.get(f"{base}/permissions/records", headers=ws["admin"]).json()
    latest = max((x for x in m18["verifications"] if x["rule_id"] == "TN-PANCHAYAT"),
                 key=lambda x: x["verified_at"])
    assert latest["status"] == "information_requested"
    # the dependent case now sees its prerequisite as unsatisfied again
    deps = api.get(f"{base}/permit-cases/{M}", headers=ws["e1"]).json()["dependencies"]
    assert deps[0]["status"] == "unsatisfied"


def test_dependencies_dashboard_and_reminders(api, ws):
    base = ws["base"]
    pan, mg = _open(api, ws, "TN-PANCHAYAT"), _open(api, ws, "TN-RD-MGNREGS")
    P, M = pan["id"], mg["id"]
    # reference-only M18 registrations count as prepared (and are labelled as such)
    for doc in ("gram-sabha-approval", "estimate"):
        assert api.post(f"{base}/permissions/documents", headers=ws["e1"], json={
            "rule_id": "TN-RD-MGNREGS", "document_id": doc, "title": f"{doc} (synthetic)",
            "reference": "File 1/2027 (synthetic)"}).status_code == 201
    c = api.get(f"{base}/permit-cases/{M}", headers=ws["e1"]).json()
    assert {r["status"] for r in c["required_documents"]} == {"registered_reference_only"}
    _act(api, ws, M, "e1", action="submit_for_review")
    _act(api, ws, M, "e2", action="approve_internal")
    sub = {"action": "record_submission", "submitted_on": TODAY,
           "reference": "Inward 20 (synthetic)"}
    r = _act(api, ws, M, "e1", **sub)
    assert r.status_code == 422 and "TN-PANCHAYAT" in r.text
    assert _act(api, ws, M, "e1", **sub, dependency_override_reason="urgent").status_code == 403
    # cycles through manual or registry dependencies are refused (M already waits on P)
    cy = _act(api, ws, P, "e1", action="set_dependencies", extra_dependencies=[M])
    assert cy.status_code == 422 and "cycle" in cy.text
    assert _act(api, ws, M, "e1", action="set_dependencies",
                extra_dependencies=[P]).status_code == 200
    # dropping a registry prerequisite needs a stated reason
    assert _act(api, ws, M, "e1", action="set_dependencies",
                rule_dependencies=[]).status_code == 422
    # deadlines need a source; reminders follow them
    later = date.today() + timedelta(days=10)
    assert _act(api, ws, P, "e1", action="set_deadlines",
                target_submission_on=later.isoformat()).status_code == 422
    assert _act(api, ws, P, "e1", action="set_deadlines", target_submission_on=later.isoformat(),
                deadline_source="collector's review meeting (synthetic)").status_code == 200
    rem = api.post(f"{base}/permit-cases/{P}/reminders", headers=ws["e1"], json={
        "remind_on": TODAY, "note": "call the panchayat office (synthetic)"}).json()
    as_of = (later + timedelta(days=1)).isoformat()
    rs = api.get(f"{base}/permit-reminders", headers=ws["e1"],
                 params={"as_of": as_of}).json()["reminders"]
    levels = {(x["case_id"], x["kind"]): x["level"] for x in rs}
    assert levels[(P, "deadline")] == "overdue" and levels[(P, "manual")] == "overdue"
    assert api.post(f"{base}/permit-reminders/{rem['id']}/dismiss",
                    headers=ws["sv"]).status_code == 403
    assert api.post(f"{base}/permit-reminders/{rem['id']}/dismiss",
                    headers=ws["e1"]).status_code == 200
    rs = api.get(f"{base}/permit-reminders", headers=ws["e1"],
                 params={"as_of": as_of}).json()["reminders"]
    assert not any(x["kind"] == "manual" for x in rs)

    db_ = api.get(f"{base}/permit-dashboard", headers=ws["sv"],
                  params={"as_of": as_of}).json()
    assert db_["totals"] == {"cases": 2, "open": 2, "officially_decided": 0, "withdrawn": 0,
                             "overdue": 1}
    assert {m["document_id"] for m in db_["missing_documents"]} == {"panchayat-resolution"}
    top = db_["bottlenecks"]["blocking_others"][0]
    assert top["case_id"] == P and top["holds_up"] == 1
    assert set(db_["bottlenecks"]["unassigned"]) == {P, M}
    depts = {d["department"]: d for d in db_["departments"]}
    assert depts["panchayat"]["open"] == 1 and depts["panchayat"]["overdue"] == 1
    assert "Village Panchayat / Block Development Officer (verify)" in depts[
        "panchayat"]["authorities"]
    assert "internal" in db_["notice"] and db_["official_decisions"]["granted"] == 0
    # withdraw needs a reason and ends the case
    assert _act(api, ws, M, "e1", action="withdraw").status_code == 422
    assert _act(api, ws, M, "e1", action="withdraw", remarks="scheme changed"
                ).json()["internal_stage"] == "withdrawn"
    assert _act(api, ws, M, "e1", action="remark", remarks="late note").status_code == 200


def test_cases_from_checklist(api, make, ws):
    cand = make.candidate(ws["pid"], "check_dam", 77.3, 8.2, code="CD-P1")
    body = {"candidate_ids": [str(cand.id)]}
    r = api.post(f"{ws['base']}/permit-cases/from-checklist", headers=ws["e1"], json=body)
    assert r.status_code == 201, r.text
    made = r.json()["created"]
    assert made and all(c["candidate_site_id"] == str(cand.id) for c in made)
    assert all(c["applicability"] in ("applicable", "undetermined") for c in made)
    again = api.post(f"{ws['base']}/permit-cases/from-checklist", headers=ws["e1"],
                     json=body).json()
    assert again["created"] == [] and len(again["skipped"]) == len(made)
    assert api.post(f"{ws['base']}/permit-cases/from-checklist", headers=ws["sv"],
                    json=body).status_code == 403
    wfd = api.get(f"{A}/permits/workflow", headers=ws["sv"]).json()
    assert wfd["actions"]["verify_decision"]["permission"] == "compliance:verify"
