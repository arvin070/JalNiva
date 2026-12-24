"""M35 field verification sync, photos and officer decisions. All data is SYNTHETIC."""

import io
import uuid

from PIL import Image

from app.models.auth import Role
from app.services.site_params import candidate_params

A = "/api/v1"
NOW = "2026-12-20T09:30:00+05:30"


def gps(lat=8.2, lon=77.3, acc=4.0):
    return {"lat": lat, "lon": lon, "accuracy_m": acc, "captured_at": NOW, "source": "device"}


def png():
    b = io.BytesIO()
    Image.new("RGB", (8, 8), "green").save(b, "PNG")
    return b.getvalue()


def test_field_sync_conflicts_photos_and_decisions(api, db, make):
    org = make.org()
    admin_u, eng_u = make.user(org, Role.ADMINISTRATOR), make.user(org, Role.CIVIL_ENGINEER)
    sv_u, sv2_u = make.user(org, Role.FIELD_SURVEYOR), make.user(org, Role.FIELD_SURVEYOR)
    admin = make.login(admin_u)
    pid = make.project(org, admin, code="KK-FIELD")["id"]
    for u, r in ((eng_u, "civil_engineer"), (sv_u, "field_surveyor"), (sv2_u, "field_surveyor")):
        api.post(f"{A}/projects/{pid}/members", headers=admin, json={"user_id": str(u.id),
                                                                    "role": r})
    sv, sv2, eng = make.login(sv_u), make.login(sv2_u), make.login(eng_u)
    site = make.candidate(pid, "check_dam", 77.3, 8.2, code="CD-0001")
    base = f"{A}/projects/{pid}/field"

    # assignment and offline download
    assert api.post(f"{base}/assignments", headers=sv, json={
        "candidate_site_id": str(site.id), "assignee_id": str(sv_u.id)}).status_code == 403
    a = api.post(f"{base}/assignments", headers=eng, json={
        "candidate_site_id": str(site.id), "assignee_id": str(sv_u.id),
        "due_on": "2027-01-10", "instructions": "Measure the channel (synthetic)"}).json()
    mine = api.get(f"{base}/assignments", headers=sv, params={"mine": True}).json()
    assert [x["candidate_code"] for x in mine["assignments"]] == ["CD-0001"]
    assert mine["assignments"][0]["latitude"] == 8.2 and mine["surveyor_id"] == str(sv_u.id)

    sid = str(uuid.uuid4())
    create = {"op_id": str(uuid.uuid4()), "submission_id": sid, "candidate_site_id": str(site.id),
              "assignment_id": a["id"], "base_revision": 0, "surveyor_id": str(sv_u.id),
              "data": {"gps": gps(), "soil": {"hsg": "C", "texture": "clay loam"},
                       "measurements": {"terrain_slope_pct": {"value": 2.5, "unit": "%"}},
                       "stream": {"flow_status": "seasonal", "flow_marks_m": 1.1},
                       "land_remarks": {"ownership_observed": "government"},
                       "community_feedback": [{"group": "farmers' meeting", "summary":
                                               "support the structure", "consent_noted": True}],
                       "hazards": [{"type": "bank erosion", "severity": "medium"}]}}

    def sync(h, *ops):
        r = api.post(f"{base}/sync", headers=h, json={"device_id": "tablet-1",
                                                      "operations": list(ops)})
        assert r.status_code == 200, r.text
        return r.json()["results"]

    bad = [{**create, "op_id": str(uuid.uuid4()), "submission_id": str(uuid.uuid4()),
            "data": {**create["data"], "soil": {"hsg": "Z"}}},
           {**create, "op_id": str(uuid.uuid4()), "submission_id": str(uuid.uuid4()),
            "data": {**create["data"], "recommendation": {"structure_type": "check_dam"}}},
           {**create, "op_id": str(uuid.uuid4()), "submission_id": str(uuid.uuid4()),
            "surveyor_id": str(sv2_u.id)},
           {**create, "op_id": str(uuid.uuid4()), "submission_id": str(uuid.uuid4()),
            "data": {"soil": {"hsg": "C"}}}]
    out = sync(sv, *bad, create)
    assert [o["result"] for o in out] == ["rejected"] * 4 + ["created"]
    assert "hsg" in out[0]["error"] and "engineers" in out[1]["error"]
    assert "surveyor differs" in out[2]["error"] and "GPS" in out[3]["error"]
    assert sync(sv, create)[0]["result"] == "duplicate"  # retried after a bad network

    # concurrent edits: different sections merge; the same section conflicts
    edit = {"submission_id": sid, "base_revision": 1}
    r1 = sync(sv, {**edit, "op_id": str(uuid.uuid4()), "changed_sections": ["soil"],
                   "data": {"soil": {"hsg": "D", "texture": "clay"}}})[0]
    assert (r1["result"], r1["revision"]) == ("updated", 2)
    r2 = sync(sv, {**edit, "op_id": str(uuid.uuid4()), "changed_sections": ["stream"],
                   "data": {"stream": {"flow_status": "perennial"}}})[0]
    assert (r2["result"], r2["revision"]) == ("merged", 3)
    r3 = sync(sv, {**edit, "op_id": str(uuid.uuid4()), "changed_sections": ["soil"],
                   "data": {"soil": {"hsg": "B"}}})[0]
    assert r3["result"] == "conflict" and r3["conflicting_sections"] == ["soil"]
    assert r3["server_data"]["soil"]["hsg"] == "D"
    r4 = sync(sv, {**edit, "base_revision": 3, "op_id": str(uuid.uuid4()),
                   "changed_sections": ["soil"], "data": {"soil": {"hsg": "C"}}})[0]
    assert (r4["result"], r4["revision"]) == ("updated", 4)
    assert sync(sv2, {**edit, "base_revision": 4, "op_id": str(uuid.uuid4()),
                      "changed_sections": ["notes"], "data": {"notes": "x"}})[0][
        "result"] == "rejected"

    # the visit appears in the survey layer at the captured position
    fc = api.get(f"{A}/projects/{pid}/layers/surveys", headers=admin).json()
    assert len(fc["features"]) == 1 and fc["features"][0]["geometry"]["coordinates"] == [77.3, 8.2]
    assert fc["features"][0]["properties"]["gps_accuracy_m"] == 4.0

    # geotagged photos: idempotent by photo id, images only
    ph = str(uuid.uuid4())
    form = {"photo_id": ph, "lat": "8.2001", "lon": "77.3002", "accuracy_m": "5",
            "taken_at": NOW, "caption": "upstream view (synthetic)"}
    p1 = api.post(f"{base}/submissions/{sid}/photos", headers=sv, data=form,
                  files={"file": ("p.png", png(), "image/png")})
    assert p1.status_code == 201, p1.text
    assert p1.json()["geotag"] == "device" and p1.json()["stored"] == "new"
    p2 = api.post(f"{base}/submissions/{sid}/photos", headers=sv, data=form,
                  files={"file": ("p.png", png(), "image/png")}).json()
    assert p2["stored"] == "already stored"
    assert api.post(f"{base}/submissions/{sid}/photos", headers=sv,
                    data={**form, "photo_id": str(uuid.uuid4())},
                    files={"file": ("n.txt", b"x", "text/plain")}).status_code == 422
    assert api.get(f"{base}/photos/{ph}", headers=admin).content[:4] == b"\x89PNG"

    # officer decision; accepted values feed site parameters and re-run M12 / M19
    dec = {"decision": "accept", "reasons": "Field data consistent (synthetic)",
           "officer_designation": "Executive Engineer (synthetic)"}
    assert api.post(f"{base}/sites/{site.id}/decision", headers=sv, json=dec).status_code == 403
    assert api.post(f"{base}/sites/{site.id}/decision", headers=eng, json=dec).status_code == 403
    d = api.post(f"{base}/sites/{site.id}/decision", headers=admin, json=dec)
    assert d.status_code == 201, d.text
    d = d.json()
    assert d["site_status"] == "field_accepted"
    assert {r["kind"] for r in d["recalculation"]["rerun"]} == {
        "structure_recommendation", "feasibility_decision"}
    assert d["recalculation"]["field_parameters"] == {
        "soil_hsg": "C", "terrain_slope_pct": 2.5, "land_status": "government"}
    db.expire_all()
    p, src = candidate_params(db, site)
    assert p["soil_hsg"] == "C" and "accepted by officer" in src["soil_hsg"]
    rec = api.get(f"{A}/projects/{pid}/analysis-results/latest", headers=admin,
                  params={"kind": "structure_recommendation"}).json()
    assert rec["result"]["candidates"][str(site.id)]["parameters"]["soil_hsg"] == "C"
    # accepted submissions are locked; the survey is marked verified
    locked = sync(sv, {**edit, "base_revision": 4, "op_id": str(uuid.uuid4()),
                       "changed_sections": ["notes"], "data": {"notes": "late"}})[0]
    assert locked["result"] == "rejected" and "locked" in locked["error"]
    fc = api.get(f"{A}/projects/{pid}/layers/surveys", headers=admin).json()
    assert fc["features"][0]["properties"]["status"] == "verified"
    view = api.get(f"{base}/sites/{site.id}", headers=sv).json()
    assert view["submissions"][0]["revision"] == 4 and len(view["submissions"][0]["photos"]) == 1
    assert view["decisions"][0]["decision"] == "accept"


def test_reassessment_reopens_the_assignment(api, make):
    org = make.org()
    admin = make.login(make.user(org, Role.ADMINISTRATOR))
    sv_u = make.user(org, Role.FIELD_SURVEYOR)
    pid = make.project(org, admin, code="KK-FLD2")["id"]
    api.post(f"{A}/projects/{pid}/members", headers=admin,
             json={"user_id": str(sv_u.id), "role": "field_surveyor"})
    sv = make.login(sv_u)
    site = make.candidate(pid, "farm_pond", 77.31, 8.21, code="FP-0001")
    base = f"{A}/projects/{pid}/field"
    a = api.post(f"{base}/assignments", headers=admin, json={
        "candidate_site_id": str(site.id), "assignee_id": str(sv_u.id)}).json()
    api.post(f"{base}/sync", headers=sv, json={"device_id": "phone-2", "operations": [{
        "op_id": str(uuid.uuid4()), "submission_id": str(uuid.uuid4()),
        "candidate_site_id": str(site.id), "assignment_id": a["id"],
        "data": {"gps": gps(8.21, 77.31, 25.0)}}]})
    assert api.get(f"{base}/assignments", headers=sv, params={"mine": True}).json()[
        "assignments"][0]["status"] == "submitted"
    r = api.post(f"{base}/sites/{site.id}/decision", headers=admin, json={
        "decision": "request_reassessment", "reasons": "GPS accuracy 25 m is too coarse",
        "officer_designation": "District Officer (synthetic)"}).json()
    assert r["site_status"] == "field_reassessment" and r["recalculation"] == {}
    assert api.get(f"{base}/assignments", headers=sv, params={"mine": True}).json()[
        "assignments"][0]["status"] == "assigned"
