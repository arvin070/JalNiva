"""Login, refresh (rotating, cookie-borne), logout, invitation registration, sessions."""

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, Request, Response, status
from sqlalchemy import select

from app.api.deps import DB, Auth, Config
from app.core.exceptions import NotFoundError
from app.core.permissions import ROLE_LABELS
from app.models.auth import AuthSession
from app.schemas.auth import (
    AcceptInvitationIn,
    InvitationPreview,
    LoginIn,
    MeOut,
    RegisterIn,
    SessionOut,
    TokenOut,
)
from app.services import audit
from app.services import auth as auth_service
from app.services import invitations as inv_service
from app.services.auth import IssuedTokens
from app.services.users import me_view

router = APIRouter(prefix="/auth", tags=["auth"])


def _set_refresh_cookie(response: Response, settings: Config, tokens: IssuedTokens) -> None:
    response.set_cookie(
        settings.refresh_cookie_name,
        tokens.refresh_token,
        expires=tokens.refresh_expires_at,
        httponly=True,  # not readable by page scripts
        secure=settings.cookie_secure,
        samesite="strict",
        path=f"{settings.api_v1_prefix}/auth",  # only sent to auth endpoints
    )


def _clear_refresh_cookie(response: Response, settings: Config) -> None:
    response.delete_cookie(
        settings.refresh_cookie_name, path=f"{settings.api_v1_prefix}/auth",
        secure=settings.cookie_secure, httponly=True, samesite="strict",
    )


def _token_response(db: DB, response: Response, settings: Config, t: IssuedTokens) -> TokenOut:
    _set_refresh_cookie(response, settings, t)
    response.headers["Cache-Control"] = "no-store"
    return TokenOut(access_token=t.access_token, expires_at=t.access_expires_at,
                    user=me_view(db, t.user))


@router.post("/login", response_model=TokenOut)
def login(body: LoginIn, request: Request, response: Response, db: DB, settings: Config):
    tokens = auth_service.login(db, settings, body.email, body.password, request)
    return _token_response(db, response, settings, tokens)


@router.post("/refresh", response_model=TokenOut)
def refresh(request: Request, response: Response, db: DB, settings: Config):
    raw = request.cookies.get(settings.refresh_cookie_name)
    tokens = auth_service.rotate_refresh_token(db, settings, raw, request)
    return _token_response(db, response, settings, tokens)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(request: Request, db: DB, settings: Config):
    """Ends the session named by the refresh cookie. Works even if the access token expired."""
    session = auth_service.session_for_refresh_token(
        db, request.cookies.get(settings.refresh_cookie_name)
    )
    if session and session.revoked_at is None:
        auth_service.revoke_session(db, session, "logout")
        audit.record(db, "auth.logout", actor_email=None, request=request,
                     entity_type="session", entity_id=session.id,
                     details={"user_id": str(session.user_id)})
        db.commit()
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    _clear_refresh_cookie(response, settings)
    return response


@router.post("/logout-all", status_code=status.HTTP_204_NO_CONTENT)
def logout_all(request: Request, auth: Auth, db: DB, settings: Config):
    count = auth_service.revoke_all_sessions(db, auth.user.id, "logout_all")
    audit.record(db, "auth.logout_all", actor=auth.user, request=request,
                 details={"sessions_revoked": count})
    db.commit()
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    _clear_refresh_cookie(response, settings)
    return response


@router.get("/invitations/{token}", response_model=InvitationPreview)
def preview_invitation(token: str, db: DB):
    inv = inv_service.get_valid_invitation(db, token)
    return InvitationPreview(
        organization_name=inv.organization.name, email=inv.email, role=inv.role,
        role_label=ROLE_LABELS[inv.role], expires_at=inv.expires_at,
    )


@router.post("/register", response_model=TokenOut, status_code=status.HTTP_201_CREATED)
def register(body: RegisterIn, request: Request, response: Response, db: DB, settings: Config):
    user = inv_service.register_with_invitation(
        db, raw_token=body.token, full_name=body.full_name, password=body.password,
        request=request,
    )
    user.last_login_at = datetime.now(UTC)
    tokens = auth_service.start_session(db, settings, user, request)
    db.commit()
    return _token_response(db, response, settings, tokens)


@router.post("/invitations/accept", response_model=MeOut)
def accept_invitation(body: AcceptInvitationIn, request: Request, auth: Auth, db: DB):
    inv_service.accept_as_existing_user(db, user=auth.user, raw_token=body.token, request=request)
    db.commit()
    return me_view(db, auth.user)


@router.get("/sessions", response_model=list[SessionOut])
def list_sessions(auth: Auth, db: DB):
    now = datetime.now(UTC)
    sessions = db.scalars(
        select(AuthSession).where(
            AuthSession.user_id == auth.user.id,
            AuthSession.revoked_at.is_(None),
            AuthSession.expires_at > now,
        ).order_by(AuthSession.last_used_at.desc())
    ).all()
    return [
        SessionOut.model_validate(s).model_copy(update={"current": s.id == auth.session_id})
        for s in sessions
    ]


@router.delete("/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke_session(session_id: uuid.UUID, request: Request, auth: Auth, db: DB):
    session = db.get(AuthSession, session_id)
    if session is None or session.user_id != auth.user.id:
        raise NotFoundError("Session not found")
    if session.revoked_at is None:
        auth_service.revoke_session(db, session, "user_revoked")
        audit.record(db, "auth.session_revoke", actor=auth.user, request=request,
                     entity_type="session", entity_id=session.id)
        db.commit()

