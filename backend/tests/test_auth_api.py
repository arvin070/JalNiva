"""M02 against a real database: login, rotation, logout, invitations, RBAC, isolation."""

from sqlalchemy import select, text

from app.models.auth import AuditLog, Role
from tests.conftest import TEST_PASSWORD

A = "/api/v1"


def _actions(db):
    db.expire_all()
    return [a.action for a in db.scalars(select(AuditLog).order_by(AuditLog.id))]


# ---- login / tokens -----------------------------------------------------------------


def test_login_returns_access_token_and_httponly_refresh_cookie(make, api):
    org = make.org()
    user = make.user(org, Role.GIS_ANALYST)
    r = api.post(f"{A}/auth/login", json={"email": user.email.upper(), "password": TEST_PASSWORD})
    assert r.status_code == 200
    body = r.json()
    assert body["token_type"] == "bearer"
    assert body["user"]["memberships"][0]["role"] == "gis_analyst"
    cookie = r.headers["set-cookie"]
    assert "jalniva_refresh=" in cookie and "HttpOnly" in cookie
    assert "SameSite=strict" in cookie and "Path=/api/v1/auth" in cookie

    me = api.get(f"{A}/users/me", headers={"Authorization": f"Bearer {body['access_token']}"})
    assert me.status_code == 200 and me.json()["email"] == user.email


def test_bad_password_and_unknown_email_look_identical(make, api, db):
    user = make.user(make.org(), Role.FIELD_SURVEYOR)
    a = api.post(f"{A}/auth/login", json={"email": user.email, "password": "wrong-Pass-1"})
    b = api.post(f"{A}/auth/login", json={"email": "nobody@example.com", "password": "x"})
    assert a.status_code == b.status_code == 401
    assert a.json()["error"]["message"] == b.json()["error"]["message"]
    assert _actions(db).count("auth.login") == 2


def test_lockout_after_repeated_failures(make, api, settings):
    user = make.user(make.org(), Role.FIELD_SURVEYOR)
    for _ in range(settings.login_max_failures):
        api.post(f"{A}/auth/login", json={"email": user.email, "password": "wrong-Pass-1"})
    r = api.post(f"{A}/auth/login", json={"email": user.email, "password": TEST_PASSWORD})
    assert r.status_code == 401  # correct password refused while locked


def test_protected_endpoint_requires_valid_token(api, make):
    assert api.get(f"{A}/users/me").status_code == 401
    r = api.get(f"{A}/users/me", headers={"Authorization": "Bearer not-a-jwt"})
    assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"


def test_refresh_rotates_and_detects_reuse(make, api):
    user = make.user(make.org(), Role.CIVIL_ENGINEER)
    api.post(f"{A}/auth/login", json={"email": user.email, "password": TEST_PASSWORD})
    first = api.cookies.get("jalniva_refresh")

    r = api.post(f"{A}/auth/refresh")
    assert r.status_code == 200
    second = api.cookies.get("jalniva_refresh")
    assert second and second != first
    access = r.json()["access_token"]

    # Replaying the old refresh token is treated as theft: the session is revoked.
    # Cookies are sent explicitly so the test does not depend on the HTTP client's cookie
    # jar (Starlette's TestClient uses httpx2 when installed, whose jar merges differently).
    api.cookies.clear()
    replay = api.post(f"{A}/auth/refresh", headers={"Cookie": f"jalniva_refresh={first}"})
    assert replay.status_code == 401
    assert api.post(f"{A}/auth/refresh",
                    headers={"Cookie": f"jalniva_refresh={second}"}).status_code == 401
    stale = {"Authorization": f"Bearer {access}"}
    assert api.get(f"{A}/users/me", headers=stale).status_code == 401


def test_logout_revokes_session_and_access_token(make, api):
    user = make.user(make.org(), Role.GIS_ANALYST)
    headers = make.login(user)
    assert api.post(f"{A}/auth/logout").status_code == 204
    assert api.get(f"{A}/users/me", headers=headers).status_code == 401
    assert api.post(f"{A}/auth/refresh").status_code == 401


def test_password_change_signs_out_other_sessions(make, api):
    user = make.user(make.org(), Role.GIS_ANALYST)
    other = make.login(user)
    current = make.login(user)
    r = api.post(f"{A}/users/me/password", headers=current,
                 json={"current_password": TEST_PASSWORD, "new_password": "New-Secret-Pass-77"})
    assert r.status_code == 204
    assert api.get(f"{A}/users/me", headers=current).status_code == 200
    assert api.get(f"{A}/users/me", headers=other).status_code == 401


def test_profile_update(make, api):
    headers = make.login(make.user(make.org(), Role.FIELD_SURVEYOR))
    r = api.patch(f"{A}/users/me", headers=headers,
                  json={"designation": "Assistant Engineer", "phone": "+91 4652 000000"})
    assert r.status_code == 200 and r.json()["designation"] == "Assistant Engineer"


# ---- invitations ----------------------------------------------------------------------


def test_invitation_registration_flow(make, api, db):
    org = make.org()
    admin_h = make.login(make.user(org, Role.ADMINISTRATOR))
    inv = api.post(f"{A}/organizations/{org.id}/invitations", headers=admin_h,
                   json={"email": "New.Surveyor@Example.com", "role": "field_surveyor"})
    assert inv.status_code == 201, inv.text
    token = inv.json()["token"]

    preview = api.get(f"{A}/auth/invitations/{token}")
    assert preview.json()["email"] == "new.surveyor@example.com"
    assert preview.json()["role_label"] == "Field Surveyor"

    weak = api.post(f"{A}/auth/register",
                    json={"token": token, "full_name": "Surveyor", "password": "weak"})
    assert weak.status_code == 422

    r = api.post(f"{A}/auth/register", json={"token": token, "full_name": "New Surveyor",
                                             "password": "Kanyakumari-Survey-9"})
    assert r.status_code == 201, r.text
    assert r.json()["user"]["memberships"][0]["role"] == "field_surveyor"

    again = api.post(f"{A}/auth/register", json={"token": token, "full_name": "Repeat User",
                                                 "password": "Kanyakumari-Survey-9"})
    assert again.status_code == 404  # single use
    assert {"invitation.create", "auth.register"} <= set(_actions(db))


def test_registration_requires_invitation(api):
    r = api.post(f"{A}/auth/register", json={"token": "x" * 40, "full_name": "Intruder",
                                             "password": "Some-Strong-Pass-1"})
    assert r.status_code == 404


def test_district_officer_cannot_invite_administrator(make, api):
    org = make.org()
    do_h = make.login(make.user(org, Role.DISTRICT_OFFICER))
    url = f"{A}/organizations/{org.id}/invitations"
    assert api.post(url, headers=do_h, json={"email": "a@example.com",
                                             "role": "administrator"}).status_code == 403
    assert api.post(url, headers=do_h, json={"email": "e@example.com",
                                             "role": "civil_engineer"}).status_code == 201


def test_field_roles_cannot_invite(make, api):
    org = make.org()
    for role in (Role.CIVIL_ENGINEER, Role.GIS_ANALYST, Role.FIELD_SURVEYOR):
        h = make.login(make.user(org, role))
        r = api.post(f"{A}/organizations/{org.id}/invitations", headers=h,
                     json={"email": "x@example.com", "role": "field_surveyor"})
        assert r.status_code == 403, role


def test_existing_user_accepts_invitation_into_second_org(make, api):
    org_a, org_b = make.org("A"), make.org("B")
    user = make.user(org_a, Role.GIS_ANALYST)
    admin_b = make.login(make.user(org_b, Role.ADMINISTRATOR))
    token = api.post(f"{A}/organizations/{org_b.id}/invitations", headers=admin_b,
                     json={"email": user.email, "role": "civil_engineer"}).json()["token"]
    r = api.post(f"{A}/auth/invitations/accept", headers=make.login(user), json={"token": token})
    assert r.status_code == 200
    assert {m["role"] for m in r.json()["memberships"]} == {"gis_analyst", "civil_engineer"}


# ---- organization management ------------------------------------------------------------


def test_last_administrator_cannot_be_removed(make, api):
    org = make.org()
    admin = make.user(org, Role.ADMINISTRATOR)
    h = make.login(admin)
    r = api.patch(f"{A}/organizations/{org.id}/members/{admin.id}", headers=h,
                  json={"is_active": False})
    assert r.status_code == 409


def test_deactivating_member_ends_their_sessions(make, api):
    org = make.org()
    admin_h = make.login(make.user(org, Role.ADMINISTRATOR))
    analyst = make.user(org, Role.GIS_ANALYST)
    analyst_h = make.login(analyst)
    r = api.patch(f"{A}/organizations/{org.id}/members/{analyst.id}", headers=admin_h,
                  json={"is_active": False})
    assert r.status_code == 200
    assert api.get(f"{A}/users/me", headers=analyst_h).status_code == 401


def test_only_platform_admin_creates_organizations(make, api):
    org = make.org()
    admin_h = make.login(make.user(org, Role.ADMINISTRATOR))
    body = {"name": "Public Works Department", "slug": "pwd-kk"}
    assert api.post(f"{A}/organizations", headers=admin_h, json=body).status_code == 403
    root_h = make.login(make.user(None, None, platform_admin=True))
    assert api.post(f"{A}/organizations", headers=root_h, json=body).status_code == 201


def test_other_organization_is_invisible(make, api):
    org_a, org_b = make.org("A"), make.org("B")
    h = make.login(make.user(org_a, Role.ADMINISTRATOR))
    assert api.get(f"{A}/organizations/{org_b.id}/members", headers=h).status_code == 404
    assert [o["id"] for o in api.get(f"{A}/organizations", headers=h).json()] == [str(org_a.id)]


# ---- projects: cross-project isolation -------------------------------------------------


def test_project_creation_requires_permission(make, api):
    org = make.org()
    h = make.login(make.user(org, Role.GIS_ANALYST))
    r = api.post(f"{A}/projects", headers=h,
                 json={"organization_id": str(org.id), "code": "KK-01", "name": "Valid name"})
    assert r.status_code == 403


def test_cross_project_access_is_denied(make, api):
    org = make.org()
    officer_h = make.login(make.user(org, Role.DISTRICT_OFFICER))
    p1 = make.project(org, officer_h, code="KK-P1")
    p2 = make.project(org, officer_h, code="KK-P2")

    analyst = make.user(org, Role.GIS_ANALYST)
    r = api.post(f"{A}/projects/{p1['id']}/members", headers=officer_h,
                 json={"user_id": str(analyst.id), "role": "gis_analyst"})
    assert r.status_code == 201
    ah = make.login(analyst)

    assert api.get(f"{A}/projects/{p1['id']}", headers=ah).status_code == 200
    # Not a member of p2: indistinguishable from a project that doesn't exist.
    assert api.get(f"{A}/projects/{p2['id']}", headers=ah).status_code == 404
    assert api.get(f"{A}/projects/{p2['id']}/members", headers=ah).status_code == 404
    assert [p["code"] for p in api.get(f"{A}/projects", headers=ah).json()] == ["KK-P1"]
    # Member, but the role lacks the permission.
    assert api.patch(f"{A}/projects/{p1['id']}", headers=ah,
                     json={"name": "renamed"}).status_code == 403


def test_other_organizations_projects_are_hidden_even_from_its_admin(make, api):
    org_a, org_b = make.org("A"), make.org("B")
    p_b = make.project(org_b, make.login(make.user(org_b, Role.ADMINISTRATOR)))
    admin_a = make.login(make.user(org_a, Role.ADMINISTRATOR))
    assert api.get(f"{A}/projects/{p_b['id']}", headers=admin_a).status_code == 404
    assert api.get(f"{A}/projects", headers=admin_a).json() == []


def test_cannot_add_user_from_another_organization(make, api):
    org_a, org_b = make.org("A"), make.org("B")
    h = make.login(make.user(org_a, Role.ADMINISTRATOR))
    p = make.project(org_a, h)
    outsider = make.user(org_b, Role.GIS_ANALYST)
    r = api.post(f"{A}/projects/{p['id']}/members", headers=h,
                 json={"user_id": str(outsider.id), "role": "gis_analyst"})
    assert r.status_code == 404


# ---- audit ------------------------------------------------------------------------------


def test_audit_log_read_scoped_and_append_only(make, api, db):
    org = make.org()
    admin_h = make.login(make.user(org, Role.ADMINISTRATOR))
    make.project(org, admin_h, code="KK-AUD")
    logs = api.get(f"{A}/audit-logs", headers=admin_h,
                   params={"organization_id": str(org.id)}).json()
    assert "project.create" in {entry["action"] for entry in logs}

    surveyor_h = make.login(make.user(org, Role.FIELD_SURVEYOR))
    r = api.get(f"{A}/audit-logs", headers=surveyor_h, params={"organization_id": str(org.id)})
    assert r.status_code == 403

    import pytest
    from sqlalchemy.exc import DBAPIError
    with pytest.raises(DBAPIError):
        db.execute(text("UPDATE audit_logs SET action = 'tampered'"))
        db.commit()
    db.rollback()


def test_projects_with_a_study_area_serialise(make, api):
    """Regression (found in the M37 audit): a project with a study area made the project
    list and detail fail with a 500."""
    org = make.org()
    h = make.login(make.user(org, Role.ADMINISTRATOR))
    area = {"type": "Polygon", "coordinates": [[[77.39, 8.2], [77.42, 8.2], [77.42, 8.23],
                                                [77.39, 8.23], [77.39, 8.2]]]}
    p = make.project(org, h, study_area=area)
    assert p["study_area"]["type"] == "MultiPolygon"  # stored as MultiPolygon
    lst = api.get("/api/v1/projects", headers=h)
    assert lst.status_code == 200 and lst.json()[0]["study_area"]["type"] == "MultiPolygon"
    r = api.patch(f"/api/v1/projects/{p['id']}", headers=h, json={"study_area": area})
    assert r.status_code == 200
    assert r.json()["study_area"]["coordinates"][0][0][0] == [77.39, 8.2]
