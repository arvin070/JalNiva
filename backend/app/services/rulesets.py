"""Rule-set versions: built-in files + engineer-authored, reviewed versions in the DB."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import NotFoundError, ValidationAppError
from app.models.rules import RuleSet
from app.rules import engine

VALIDATORS: dict[str, Callable[[dict], list[str]]] = {
    "structure_recommendation": engine.validate_structure_rules,
}


def register_validator(kind: str, fn: Callable[[dict], list[str]]) -> None:
    VALIDATORS[kind] = fn


def validate(kind: str, content: dict) -> None:
    fn = VALIDATORS.get(kind)
    if fn is None:
        raise ValidationAppError(f"Unknown rule kind '{kind}'", details={"kinds": list(VALIDATORS)})
    if content.get("kind") != kind:
        raise ValidationAppError(f"content.kind must be '{kind}'")
    errors = fn(content)
    if errors:
        raise ValidationAppError("Rule set is invalid", details=errors)


def resolve(db: Session, kind: str, version: str | None) -> tuple[dict, dict[str, Any]]:
    """Explicit version (built-in or DB, any status) or, by default, the most recently
    approved DB version, falling back to the newest built-in file."""
    builtin = engine.builtin_versions(kind)
    if version:
        row = db.scalar(select(RuleSet).where(RuleSet.kind == kind, RuleSet.version == version))
        if row is not None:
            if row.status == "retired":
                raise ValidationAppError(f"Rule set {kind} {version} is retired")
            return row.content, {"source": "engineer_version", "status": row.status,
                                 "version": row.version, "checksum": row.checksum_sha256,
                                 "reviewed_by": str(row.reviewed_by_id) if row.reviewed_by_id
                                 else None}
        if version in builtin:
            c = builtin[version]
            return c, {"source": "builtin_file", "status": c.get("status"), "version": version,
                       "checksum": engine.checksum(c)}
        raise NotFoundError(f"Rule set {kind} {version} not found")
    row = db.scalar(select(RuleSet).where(RuleSet.kind == kind, RuleSet.status == "approved")
                    .order_by(RuleSet.reviewed_at.desc()))
    if row is not None:
        return resolve(db, kind, row.version)
    if not builtin:
        raise NotFoundError(f"No rule set of kind {kind}")
    latest = sorted(builtin)[-1]
    return resolve(db, kind, latest)


def export_file(storage_dir: str, row: RuleSet) -> str:
    """Write an approved version as a versioned configuration file."""
    folder = Path(storage_dir) / "rules" / row.kind
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{row.version}.json"
    path.write_text(json.dumps({**row.content, "status": "approved",
                                "approved_at": row.reviewed_at.isoformat()}, indent=2,
                               sort_keys=True))
    return str(path.relative_to(Path(storage_dir)))
