"""Append-only audit trail. Callers add the entry to their transaction and commit."""

import ipaddress
import uuid
from typing import Any

from fastapi import Request
from sqlalchemy.orm import Session

from app.core.logging import get_logger, request_id_ctx
from app.models.auth import AuditLog, User

log = get_logger("jalniva.audit")


def client_ip(request: Request | None) -> str | None:
    """Peer IP if it is a real address (unix sockets and test clients report names)."""
    host = request.client.host if request and request.client else None
    try:
        return str(ipaddress.ip_address(host)) if host else None
    except ValueError:
        return None


def user_agent(request: Request | None) -> str | None:
    return request.headers.get("user-agent", "")[:400] if request else None


def record(
    db: Session,
    action: str,
    *,
    actor: User | None = None,
    actor_email: str | None = None,
    request: Request | None = None,
    outcome: str = "success",
    entity_type: str | None = None,
    entity_id: Any = None,
    organization_id: uuid.UUID | None = None,
    project_id: uuid.UUID | None = None,
    details: dict[str, Any] | None = None,
    message: str | None = None,
) -> AuditLog:
    entry = AuditLog(
        action=action,
        outcome=outcome,
        actor_user_id=actor.id if actor else None,
        actor_email=actor.email if actor else actor_email,
        entity_type=entity_type,
        entity_id=str(entity_id) if entity_id is not None else None,
        organization_id=organization_id,
        project_id=project_id,
        ip_address=client_ip(request),
        user_agent=user_agent(request),
        request_id=request_id_ctx.get(),
        details=details or {},
        message=message,
    )
    db.add(entry)
    log.info(
        "audit",
        extra={"action": action, "outcome": outcome, "entity_type": entity_type,
               "entity_id": entry.entity_id, "actor": entry.actor_email},
    )
    return entry
