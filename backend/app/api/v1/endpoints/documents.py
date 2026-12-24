"""M29 government project document organizer."""

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Request, Response, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import DB, Config, ProjectContext, require_project
from app.core.exceptions import ForbiddenError, NotFoundError, ValidationAppError
from app.core.permissions import Permission
from app.documents import extract as ex
from app.documents import service as svc
from app.models.compliance import ComplianceDocument
from app.models.documents import DocumentVersion, ProjectDocument
from app.models.geo import CandidateSite
from app.services import audit, rulesets
from app.services.ingest import store_for

rulesets.register_validator("document_organizer", svc.validate_rules)

router = APIRouter(prefix="/projects/{project_id}/documents", tags=["documents"])
Reader = Annotated[ProjectContext, Depends(require_project(Permission.PROJECT_READ))]
Uploader = Annotated[ProjectContext, Depends(require_project(Permission.DOCUMENT_UPLOAD))]


def _log(db, ctx, request, action, entity_id=None, **details):
    audit.record(db, action, actor=ctx.auth.user, request=request,
                 entity_type="project_document", entity_id=entity_id,
                 project_id=ctx.project.id, organization_id=ctx.project.organization_id,
                 details=details)


def _doc(db, ctx, doc_id) -> ProjectDocument:
    d = db.get(ProjectDocument, doc_id)
    if d is None or d.project_id != ctx.project.id or d.status != "active":
        raise NotFoundError("Document not found")
    if not svc.can_read(ctx.role, d):
        raise NotFoundError("Document not found")  # restricted documents are not enumerable
    return d


@router.get("/folders")
def folders(ctx: Reader, db: DB):
    """The 12 standard folders (created for the project on first use) with counts."""
    content, meta = svc.rules(db)
    fs = svc.ensure_folders(db, ctx.project.id)
    db.commit()
    docs = svc.readable(db, ctx.project.id, ctx.role)
    count = {}
    for d in docs:
        count[d.folder_code] = count.get(d.folder_code, 0) + 1
    out = [{"code": f.code, "name": f.name, "path": f"{f.code} {f.name}",
            "documents": count.get(f.code, 0), "created_at": f.created_at.isoformat()}
           for f in fs]
    if count.get(None):
        out.append({"code": svc.UNFILED[0], "name": svc.UNFILED[1],
                    "documents": count[None]})
    return {"folders": out, "rules": meta, "ocr": ex.ocr_status(),
            "doc_types": [{k: t[k] for k in ("id", "folder", "name")}
                          for t in content["doc_types"]]}


@router.post("", status_code=status.HTTP_201_CREATED)
def upload(request: Request, ctx: Uploader, db: DB, settings: Config,
           file: Annotated[UploadFile, File()],
           title: Annotated[str | None, Form(max_length=300)] = None,
           folder_code: Annotated[str | None, Form()] = None,
           doc_type: Annotated[str | None, Form()] = None,
           access_level: Annotated[str | None, Form()] = None,
           candidate_id: Annotated[uuid.UUID | None, Form()] = None,
           compliance_document_id: Annotated[uuid.UUID | None, Form()] = None,
           tags: Annotated[str | None, Form(description="comma-separated")] = None,
           expected_sha256: Annotated[str | None, Form()] = None,
           note: Annotated[str | None, Form()] = None):
    """Upload a file. Text is extracted (OCR when needed and available) and the document
    is classified by keywords unless a folder / type is given."""
    content, _ = svc.rules(db)
    svc.ensure_folders(db, ctx.project.id)
    codes = {f["code"]: f for f in content["folders"]}
    types = {t["id"]: t for t in content["doc_types"]}
    if folder_code and folder_code not in codes:
        raise ValidationAppError("Unknown folder", details={"folders": list(codes)})
    if doc_type and doc_type not in types:
        raise ValidationAppError("Unknown doc_type", details={"doc_types": list(types)})
    if candidate_id:
        c = db.get(CandidateSite, candidate_id)
        if c is None or c.project_id != ctx.project.id:
            raise ValidationAppError("Candidate not in this project")
    if compliance_document_id:
        cd = db.get(ComplianceDocument, compliance_document_id)
        if cd is None or cd.project_id != ctx.project.id:
            raise ValidationAppError("Permission document record not in this project")
    d = ProjectDocument(project_id=ctx.project.id, title=title or (file.filename or "document"),
                        candidate_site_id=candidate_id,
                        compliance_document_id=compliance_document_id,
                        tags=[t.strip() for t in (tags or "").split(",") if t.strip()],
                        created_by_id=ctx.auth.user.id, history=[], access_level="project")
    db.add(d)
    db.flush()
    v = svc.store_version(db, store_for(settings), d, file.file, file.filename or "upload.bin",
                          settings.max_upload_mb * 1024 * 1024, ctx.auth.user.id, note,
                          expected_sha256)
    cl = svc.classify(content, d.title, v.file_name, v.text or "")
    d.classification = cl
    d.doc_type = doc_type or cl["doc_type"] or (
        next((t["id"] for t in content["doc_types"] if t["folder"] == folder_code), None)
        if folder_code else None)
    d.folder_code = folder_code or (types[doc_type]["folder"] if doc_type else cl["folder"])
    d.access_level = svc.check_access_level(
        access_level or codes.get(d.folder_code, {}).get("default_access", "project"))
    if not svc.can_read(ctx.role, d):
        raise ForbiddenError("You cannot upload a document at an access level you cannot read")
    d.history = [{"at": datetime.now(UTC).isoformat(), "by": str(ctx.auth.user.id),
                  "action": "uploaded", "version": 1,
                  "filed_by": "user" if folder_code or doc_type else "classifier"}]
    _log(db, ctx, request, "documents.upload", d.id, sha256=v.sha256, folder=d.folder_code,
         doc_type=d.doc_type, classified=cl["confidence"])
    db.commit()
    return svc.doc_view(db, content, d, versions=True)


@router.get("")
def list_documents(ctx: Reader, db: DB, folder: str | None = None, doc_type: str | None = None):
    content, _ = svc.rules(db)
    docs = [d for d in svc.readable(db, ctx.project.id, ctx.role)
            if (folder is None or (d.folder_code or "00") == folder)
            and (doc_type is None or d.doc_type == doc_type)]
    return [svc.doc_view(db, content, d) for d in docs]


@router.get("/index")
def index(ctx: Reader, db: DB):
    """Searchable index of every document you can read (current versions)."""
    content, _ = svc.rules(db)
    return svc.index_rows(db, content, svc.readable(db, ctx.project.id, ctx.role))


@router.get("/index.csv")
def index_csv(ctx: Reader, db: DB):
    content, _ = svc.rules(db)
    rows = svc.index_rows(db, content, svc.readable(db, ctx.project.id, ctx.role))
    return Response(svc.index_csv(rows), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="document_index.csv"'})


@router.get("/search")
def search(ctx: Reader, db: DB, q: str, folder: str | None = None, doc_type: str | None = None):
    if len(q.strip()) < 2:
        raise ValidationAppError("Search text must have at least 2 characters")
    return svc.search(db, ctx.project.id, ctx.role, q.strip(), folder, doc_type)


@router.get("/packages")
def packages(ctx: Reader, db: DB):
    content, meta = svc.rules(db)
    return {"packages": content["packages"], "rules": meta}


@router.get("/packages/{package_id}")
def package(package_id: str, ctx: Reader, db: DB):
    return svc.package(db, ctx.project.id, ctx.role, package_id)


@router.get("/packages/{package_id}/download.zip")
def package_zip(package_id: str, request: Request, ctx: Reader, db: DB, settings: Config):
    rep = svc.package(db, ctx.project.id, ctx.role, package_id)
    content, _ = svc.rules(db)
    docs = [db.get(ProjectDocument, uuid.UUID(i["id"])) for i in rep["items"]]
    readme = (f"Document package: {rep['package']['name']} for "
              f"{rep['package']['officer_designation']}\n"
              f"Purpose: {rep['package']['purpose']}\n\n"
              + ("MISSING REQUIRED ATTACHMENTS:\n" + "\n".join(
                  f"- {m['name']}: {m['reason']}" for m in rep["missing_required"]) + "\n\n"
                 if rep["missing_required"] else "All required document types present.\n\n")
              + rep["notice"] + "\nVerify each file against the SHA-256 in index.csv.\n")
    data = svc.zip_bytes(db, store_for(settings), content, docs,
                         {"package": rep["package"], "missing_required":
                          rep["missing_required"]}, readme)
    _log(db, ctx, request, "documents.package_export", None, package=package_id,
         files=len(docs), missing=[m["doc_type"] for m in rep["missing_required"]])
    db.commit()
    return Response(data, media_type="application/zip", headers={
        "Content-Disposition": f'attachment; filename="package_{package_id}.zip"'})


@router.get("/missing-attachments")
def missing_attachments(ctx: Reader, db: DB):
    content, _ = svc.rules(db)
    out = {p["id"]: svc.package(db, ctx.project.id, ctx.role, p["id"])
           for p in content["packages"]}
    unfiled = [d.title for d in svc.readable(db, ctx.project.id, ctx.role) if not d.folder_code]
    return {"packages": {k: {"complete": v["complete"], "missing_required":
                             v["missing_required"]} for k, v in out.items()},
            "permission_records_without_file": next(iter(out.values()))[
                "permission_records_without_file"] if out else [],
            "unfiled_documents": unfiled}


@router.get("/export.zip")
def export_zip(request: Request, ctx: Reader, db: DB, settings: Config,
               folder: str | None = None):
    content, _ = svc.rules(db)
    docs = [d for d in svc.readable(db, ctx.project.id, ctx.role)
            if folder is None or (d.folder_code or "00") == folder]
    data = svc.zip_bytes(db, store_for(settings), content, docs,
                         {"project": ctx.project.code, "folder": folder})
    _log(db, ctx, request, "documents.export", None, folder=folder, files=len(docs))
    db.commit()
    name = f"{ctx.project.code}_documents{'_' + folder if folder else ''}.zip"
    return Response(data, media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/{document_id}")
def get_document(document_id: uuid.UUID, ctx: Reader, db: DB):
    content, _ = svc.rules(db)
    return svc.doc_view(db, content, _doc(db, ctx, document_id), versions=True)


@router.get("/{document_id}/text")
def document_text(document_id: uuid.UUID, ctx: Reader, db: DB, version: int | None = None):
    d = _doc(db, ctx, document_id)
    v = db.scalar(select(DocumentVersion).where(DocumentVersion.document_id == d.id,
                                                DocumentVersion.version ==
                                                (version or d.current_version)))
    if v is None:
        raise NotFoundError("Version not found")
    return {"version": v.version, "text_method": v.text_method, "text": v.text or ""}


@router.post("/{document_id}/versions", status_code=status.HTTP_201_CREATED)
def new_version(document_id: uuid.UUID, request: Request, ctx: Uploader, db: DB,
                settings: Config, file: Annotated[UploadFile, File()],
                note: Annotated[str, Form(min_length=3)],
                expected_sha256: Annotated[str | None, Form()] = None):
    content, _ = svc.rules(db)
    d = _doc(db, ctx, document_id)
    svc.require_editor(ctx.role, d, ctx.auth.user.id)
    prev = svc.current(db, d)
    v = svc.store_version(db, store_for(settings), d, file.file, file.filename or "upload.bin",
                          settings.max_upload_mb * 1024 * 1024, ctx.auth.user.id, note,
                          expected_sha256)
    if v.sha256 == prev.sha256:
        raise ValidationAppError("This file is identical to the current version")
    d.history = [*d.history, {"at": datetime.now(UTC).isoformat(), "by": str(ctx.auth.user.id),
                              "action": "new version", "version": v.version, "note": note}]
    _log(db, ctx, request, "documents.version", d.id, version=v.version, sha256=v.sha256)
    db.commit()
    return svc.doc_view(db, content, d, versions=True)


@router.get("/{document_id}/versions/{version}/download")
def download(document_id: uuid.UUID, version: int, request: Request, ctx: Reader, db: DB,
             settings: Config):
    d = _doc(db, ctx, document_id)
    v = db.scalar(select(DocumentVersion).where(DocumentVersion.document_id == d.id,
                                                DocumentVersion.version == version))
    if v is None:
        raise NotFoundError("Version not found")
    _log(db, ctx, request, "documents.download", d.id, version=version)
    db.commit()
    return FileResponse(store_for(settings).resolve(v.storage_uri), filename=v.file_name,
                        media_type=v.media_type or "application/octet-stream",
                        headers={"X-Content-SHA256": v.sha256})


class DocEdit(BaseModel):
    title: str | None = Field(default=None, min_length=2, max_length=300)
    folder_code: str | None = None
    doc_type: str | None = None
    access_level: str | None = None
    tags: list[str] | None = None
    reason: str = Field(min_length=3)


@router.put("/{document_id}")
def edit(document_id: uuid.UUID, body: DocEdit, request: Request, ctx: Uploader, db: DB):
    content, _ = svc.rules(db)
    d = _doc(db, ctx, document_id)
    svc.require_editor(ctx.role, d, ctx.auth.user.id)
    codes = {f["code"] for f in content["folders"]}
    types = {t["id"] for t in content["doc_types"]}
    changes = {}
    if body.folder_code is not None:
        if body.folder_code not in codes:
            raise ValidationAppError("Unknown folder")
        changes["folder_code"] = [d.folder_code, body.folder_code]
        d.folder_code = body.folder_code
    if body.doc_type is not None:
        if body.doc_type not in types:
            raise ValidationAppError("Unknown doc_type")
        changes["doc_type"] = [d.doc_type, body.doc_type]
        d.doc_type = body.doc_type
    if body.access_level is not None:
        changes["access_level"] = [d.access_level, svc.check_access_level(body.access_level)]
        d.access_level = body.access_level
        if not svc.can_read(ctx.role, d):
            raise ForbiddenError("You cannot set an access level you cannot read")
    if body.title:
        changes["title"] = [d.title, body.title]
        d.title = body.title
    if body.tags is not None:
        d.tags = body.tags
    d.updated_at = datetime.now(UTC)
    d.history = [*d.history, {"at": d.updated_at.isoformat(), "by": str(ctx.auth.user.id),
                              "action": "edited", "reason": body.reason, "changed": changes}]
    _log(db, ctx, request, "documents.edit", d.id, changed=changes, reason=body.reason)
    db.commit()
    return svc.doc_view(db, content, d, versions=True)


@router.post("/{document_id}/verify")
def verify_checksums(document_id: uuid.UUID, request: Request, ctx: Reader, db: DB,
                     settings: Config):
    """Recompute SHA-256 of every stored version and compare with the recorded value."""
    d = _doc(db, ctx, document_id)
    res = svc.verify(db, store_for(settings), d)
    _log(db, ctx, request, "documents.verify", d.id,
         result={str(r["version"]): r["status"] for r in res})
    db.commit()
    return {"document_id": str(d.id), "versions": res,
            "all_ok": all(r["status"] == "ok" for r in res)}


@router.delete("/{document_id}")
def archive(document_id: uuid.UUID, request: Request, ctx: Uploader, db: DB,
            reason: str = "archived"):
    """Archive (not delete): files and versions are kept."""
    d = _doc(db, ctx, document_id)
    svc.require_editor(ctx.role, d, ctx.auth.user.id)
    d.status = "archived"
    d.history = [*d.history, {"at": datetime.now(UTC).isoformat(),
                              "by": str(ctx.auth.user.id), "action": "archived",
                              "reason": reason}]
    _log(db, ctx, request, "documents.archive", d.id, reason=reason)
    db.commit()
    return {"id": str(d.id), "status": d.status}

