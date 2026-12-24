"""Read-only access to stored analysis results of any kind (M33 dashboards).

Modules store their runs as AnalysisResult rows; several have no list endpoint of their
own. This lists them uniformly so screens can find the latest run instead of hardcoding.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select

from app.api.deps import DB, ProjectContext, require_project
from app.core.exceptions import NotFoundError
from app.core.permissions import Permission
from app.models.hydro import AnalysisResult

router = APIRouter(prefix="/projects/{project_id}/analysis-results", tags=["analysis results"])
Reader = Annotated[ProjectContext, Depends(require_project(Permission.PROJECT_READ))]


def _summary(r: AnalysisResult) -> dict:
    res = r.result or {}
    return {"id": str(r.id), "kind": r.kind, "created_at": r.created_at.isoformat(),
            "created_by_id": str(r.created_by_id) if r.created_by_id else None,
            "candidates": len(res.get("candidates") or {}) if isinstance(
                res.get("candidates"), dict) else None,
            "warnings": (res.get("warnings") or [])[:5] if isinstance(res.get("warnings"),
                                                                        list) else []}


@router.get("/kinds")
def kinds(ctx: Reader, db: DB):
    rows = db.execute(select(AnalysisResult.kind, func.count(), func.max(
        AnalysisResult.created_at)).where(AnalysisResult.project_id == ctx.project.id)
        .group_by(AnalysisResult.kind).order_by(AnalysisResult.kind))
    return [{"kind": k, "count": n, "latest_at": t.isoformat()} for k, n, t in rows]


@router.get("")
def list_results(ctx: Reader, db: DB, kind: str | None = None,
                 limit: Annotated[int, Query(ge=1, le=200)] = 50):
    q = select(AnalysisResult).where(AnalysisResult.project_id == ctx.project.id)
    if kind:
        q = q.where(AnalysisResult.kind == kind)
    return [_summary(r) for r in db.scalars(q.order_by(AnalysisResult.created_at.desc())
                                            .limit(limit))]


@router.get("/latest")
def latest(ctx: Reader, db: DB, kind: str):
    r = db.scalar(select(AnalysisResult).where(
        AnalysisResult.project_id == ctx.project.id, AnalysisResult.kind == kind)
        .order_by(AnalysisResult.created_at.desc()).limit(1))
    if r is None:
        raise NotFoundError(f"No stored '{kind}' result in this project")
    return {**_summary(r), "params": r.params, "result": r.result}


@router.get("/{result_id}")
def get_result(result_id: uuid.UUID, ctx: Reader, db: DB):
    r = db.get(AnalysisResult, result_id)
    if r is None or r.project_id != ctx.project.id:
        raise NotFoundError("Result not found")
    return {**_summary(r), "params": r.params, "result": r.result}
