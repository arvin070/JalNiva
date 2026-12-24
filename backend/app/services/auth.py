"""Login, session issue, refresh-token rotation with reuse detection, and revocation."""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastapi import Request
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import UnauthorizedError
from app.core.security import (
    create_access_token,
    hash_password,
    hash_token,
    needs_rehash,
    new_opaque_token,
    verify_password,
)
from app.models.auth import AuthSession, RefreshToken, User
from app.services import audit
from app.services.audit import client_ip, user_agent

INVALID_LOGIN = "Invalid email or password. Repeated failures temporarily lock the account."


@dataclass
class IssuedTokens:
    user: User
    session: AuthSession
    access_token: str
    access_expires_at: datetime
    refresh_token: str
    refresh_expires_at: datetime


def normalise_email(email: str) -> str:
    return email.strip().lower()


def _now() -> datetime:
    return datetime.now(UTC)


def _issue_refresh(db: Session, settings: Settings, session: AuthSession) -> tuple[str, datetime]:
    raw = new_opaque_token()
    # A refresh token never outlives its session.
    expires = min(_now() + timedelta(days=settings.refresh_token_ttl_days), session.expires_at)
    db.add(RefreshToken(session_id=session.id, token_hash=hash_token(raw), expires_at=expires))
    return raw, expires


def start_session(
    db: Session, settings: Settings, user: User, request: Request | None
) -> IssuedTokens:
    session = AuthSession(
        id=uuid.uuid4(),
        user_id=user.id,
        expires_at=_now() + timedelta(days=settings.refresh_token_ttl_days),
        ip_address=client_ip(request),
        user_agent=user_agent(request),
    )
    db.add(session)
    db.flush()
    refresh, refresh_exp = _issue_refresh(db, settings, session)
    access, access_exp = create_access_token(settings, user_id=user.id, session_id=session.id)
    return IssuedTokens(user, session, access, access_exp, refresh, refresh_exp)


def login(
    db: Session, settings: Settings, email: str, password: str, request: Request | None
) -> IssuedTokens:
    email = normalise_email(email)
    user = db.scalar(select(User).where(User.email == email).with_for_update())
    # Always run one hash verification so response time doesn't reveal unknown emails.
    password_ok = verify_password(password, user.password_hash if user else None)
    now = _now()

    if user is None or not user.is_active:
        audit.record(db, "auth.login", actor_email=email, request=request, outcome="failure",
                     details={"reason": "unknown_or_inactive"})
        db.commit()
        raise UnauthorizedError(INVALID_LOGIN)

    if user.locked_until and user.locked_until > now:
        audit.record(db, "auth.login", actor=user, request=request, outcome="failure",
                     details={"reason": "locked"})
        db.commit()
        raise UnauthorizedError(INVALID_LOGIN)

    if not password_ok:
        user.failed_login_count += 1
        details = {"reason": "bad_password", "failures": user.failed_login_count}
        if user.failed_login_count >= settings.login_max_failures:
            user.locked_until = now + timedelta(minutes=settings.login_lockout_minutes)
            user.failed_login_count = 0
            details["locked_until"] = user.locked_until.isoformat()
        audit.record(db, "auth.login", actor=user, request=request, outcome="failure",
                     details=details)
        db.commit()
        raise UnauthorizedError(INVALID_LOGIN)

    user.failed_login_count = 0
    user.locked_until = None
    user.last_login_at = now
    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)
    tokens = start_session(db, settings, user, request)
    audit.record(db, "auth.login", actor=user, request=request, entity_type="session",
                 entity_id=tokens.session.id)
    db.commit()
    return tokens


def rotate_refresh_token(
    db: Session, settings: Settings, raw_token: str | None, request: Request | None
) -> IssuedTokens:
    if not raw_token:
        raise UnauthorizedError("Refresh token missing")
    token = db.scalar(
        select(RefreshToken).where(RefreshToken.token_hash == hash_token(raw_token))
        .with_for_update()
    )
    if token is None:
        raise UnauthorizedError("Invalid refresh token")

    session = db.get(AuthSession, token.session_id)
    user = db.get(User, session.user_id) if session else None
    now = _now()

    if token.used_at is not None:
        # A rotated token came back: it was copied. Kill the whole session.
        if session and session.revoked_at is None:
            revoke_session(db, session, "refresh_token_reuse")
        audit.record(db, "auth.refresh_reuse_detected", actor=user, request=request,
                     outcome="failure", entity_type="session", entity_id=token.session_id)
        db.commit()
        raise UnauthorizedError("Refresh token already used; session revoked")

    if (
        session is None
        or user is None
        or not user.is_active
        or session.revoked_at is not None
        or token.expires_at <= now
        or session.expires_at <= now
    ):
        raise UnauthorizedError("Session expired; sign in again")

    token.used_at = now
    session.last_used_at = now
    refresh, refresh_exp = _issue_refresh(db, settings, session)
    access, access_exp = create_access_token(settings, user_id=user.id, session_id=session.id)
    db.commit()
    return IssuedTokens(user, session, access, access_exp, refresh, refresh_exp)


def revoke_session(db: Session, session: AuthSession, reason: str) -> None:
    session.revoked_at = _now()
    session.revoke_reason = reason


def session_for_refresh_token(db: Session, raw_token: str | None) -> AuthSession | None:
    if not raw_token:
        return None
    token = db.scalar(select(RefreshToken).where(RefreshToken.token_hash == hash_token(raw_token)))
    return db.get(AuthSession, token.session_id) if token else None


def revoke_all_sessions(
    db: Session, user_id: uuid.UUID, reason: str, *, keep: uuid.UUID | None = None
) -> int:
    stmt = (
        update(AuthSession)
        .where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None))
        .values(revoked_at=_now(), revoke_reason=reason)
    )
    if keep is not None:
        stmt = stmt.where(AuthSession.id != keep)
    return db.execute(stmt).rowcount or 0
