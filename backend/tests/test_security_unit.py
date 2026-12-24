"""M02 security primitives and RBAC tables (no database)."""

import time
import uuid

import jwt
import pytest

from app.core.config import Settings
from app.core.permissions import (
    GRANTABLE_ROLES,
    ROLE_PERMISSIONS,
    Permission,
    can_grant,
    has_permission,
)
from app.core.security import (
    TokenError,
    create_access_token,
    decode_access_token,
    hash_password,
    hash_token,
    password_problems,
    verify_password,
)
from app.models.auth import Role


def test_password_hash_is_argon2id_and_salted():
    a, b = hash_password("Correct-Horse-9"), hash_password("Correct-Horse-9")
    assert a.startswith("$argon2id$") and a != b
    assert verify_password("Correct-Horse-9", a)
    assert not verify_password("wrong", a)
    assert not verify_password("anything", None)
    assert not verify_password("anything", "not-a-hash")


def test_password_policy():
    assert password_problems("Short1!") != []
    assert password_problems("alllowercaseletters") != []
    assert password_problems("Field-Survey-2026") == []
    assert password_problems("Priya-Field-2026", "priya@example.com") != []


def test_access_token_roundtrip_and_tampering():
    s = Settings(_env_file=None)
    uid, sid = uuid.uuid4(), uuid.uuid4()
    token, _ = create_access_token(s, user_id=uid, session_id=sid)
    claims = decode_access_token(s, token)
    assert claims["sub"] == str(uid) and claims["sid"] == str(sid)

    with pytest.raises(TokenError):
        decode_access_token(Settings(_env_file=None, jwt_secret="x" * 40), token)
    # "alg: none" tokens must be rejected.
    unsigned = jwt.encode({"sub": str(uid), "sid": str(sid), "typ": "access",
                           "iat": int(time.time()), "exp": int(time.time()) + 60,
                           "iss": "jalniva"}, key=None, algorithm="none")
    with pytest.raises(TokenError):
        decode_access_token(s, unsigned)


def test_expired_access_token_rejected():
    s = Settings(_env_file=None, access_token_ttl_minutes=-1)
    token, _ = create_access_token(s, user_id=uuid.uuid4(), session_id=uuid.uuid4())
    with pytest.raises(TokenError):
        decode_access_token(s, token)


def test_token_hash_is_stable_sha256():
    assert hash_token("abc") == hash_token("abc")
    assert len(hash_token("abc")) == 64


def test_production_requires_strong_secret():
    with pytest.raises(ValueError):
        Settings(_env_file=None, environment="production")
    s = Settings(_env_file=None, environment="production", jwt_secret="k" * 48)
    assert s.cookie_secure is True


def test_every_role_has_permissions_and_admin_has_all():
    assert set(ROLE_PERMISSIONS) == set(Role)
    assert ROLE_PERMISSIONS[Role.ADMINISTRATOR] == frozenset(Permission)


@pytest.mark.parametrize(
    ("role", "permission", "allowed"),
    [
        (Role.FIELD_SURVEYOR, Permission.SURVEY_SUBMIT, True),
        (Role.FIELD_SURVEYOR, Permission.DATASET_IMPORT, False),
        (Role.FIELD_SURVEYOR, Permission.PROJECT_CREATE, False),
        (Role.GIS_ANALYST, Permission.DATASET_IMPORT, True),
        (Role.GIS_ANALYST, Permission.USERS_INVITE, False),
        (Role.CIVIL_ENGINEER, Permission.STRUCTURE_WRITE, True),
        (Role.CIVIL_ENGINEER, Permission.AUDIT_READ, False),
        (Role.DISTRICT_OFFICER, Permission.PROJECT_CREATE, True),
        (Role.DISTRICT_OFFICER, Permission.USERS_MANAGE, False),
        (None, Permission.PROJECT_READ, False),
    ],
)
def test_permission_matrix(role, permission, allowed):
    assert has_permission(role, permission) is allowed


def test_role_granting():
    assert can_grant(Role.ADMINISTRATOR, Role.ADMINISTRATOR)
    assert can_grant(Role.DISTRICT_OFFICER, Role.FIELD_SURVEYOR)
    assert not can_grant(Role.DISTRICT_OFFICER, Role.ADMINISTRATOR)
    assert not can_grant(Role.DISTRICT_OFFICER, Role.DISTRICT_OFFICER)
    assert not can_grant(Role.GIS_ANALYST, Role.FIELD_SURVEYOR)
    assert Role.CIVIL_ENGINEER not in GRANTABLE_ROLES
