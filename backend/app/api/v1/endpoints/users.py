from fastapi import APIRouter, Request, status

from app.api.deps import DB, Auth
from app.core.exceptions import UnauthorizedError, ValidationAppError
from app.core.security import hash_password, password_problems, verify_password
from app.models.base import utcnow
from app.schemas.auth import MeOut, PasswordChange, ProfileUpdate
from app.services import audit
from app.services.auth import revoke_all_sessions
from app.services.users import me_view

router = APIRouter(prefix="/users", tags=["users"])


@router.get("/me", response_model=MeOut)
def get_me(auth: Auth, db: DB):
    return me_view(db, auth.user)


@router.patch("/me", response_model=MeOut)
def update_me(body: ProfileUpdate, request: Request, auth: Auth, db: DB):
    changes = body.model_dump(exclude_unset=True)
    for key, value in changes.items():
        setattr(auth.user, key, value.strip() if isinstance(value, str) else value)
    audit.record(db, "user.profile_update", actor=auth.user, request=request,
                 entity_type="user", entity_id=auth.user.id,
                 details={"fields": sorted(changes)})
    db.commit()
    return me_view(db, auth.user)


@router.post("/me/password", status_code=status.HTTP_204_NO_CONTENT)
def change_password(body: PasswordChange, request: Request, auth: Auth, db: DB):
    user = auth.user
    if not verify_password(body.current_password, user.password_hash):
        audit.record(db, "user.password_change", actor=user, request=request, outcome="failure")
        db.commit()
        raise UnauthorizedError("Current password is incorrect")
    problems = password_problems(body.new_password, user.email)
    if body.new_password == body.current_password:
        problems.append("must differ from the current password")
    if problems:
        raise ValidationAppError("Password does not meet the policy", details=problems)
    user.password_hash = hash_password(body.new_password)
    user.password_changed_at = utcnow()
    # Every other login is signed out; this one stays.
    revoked = revoke_all_sessions(db, user.id, "password_change", keep=auth.session_id)
    audit.record(db, "user.password_change", actor=user, request=request,
                 details={"other_sessions_revoked": revoked})
    db.commit()
