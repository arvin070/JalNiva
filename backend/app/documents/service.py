"""M29 project document organizer: fixed government folder structure, uploads with
checksums and versions, extraction/OCR, keyword classification, access levels, search,
officer packages with missing-attachment reports, and ZIP export."""

import csv
import io
import json
import mimetypes
import re
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.exceptions import ForbiddenError, NotFoundError, ValidationAppError
from app.core.permissions import Permission, has_permission
from app.documents import extract as ex
from app.ingest.storage import ObjectStore, sha256_file
from app.models.compliance import ComplianceDocument
from app.models.documents import DocumentFolder, DocumentVersion, ProjectDocument
from app.services import rulesets

ACCESS = {"project": Permission.PROJECT_READ,
          "restricted": Permission.DATASET_READ_RESTRICTED,
          "officers": Permission.COMPLIANCE_VERIFY}
UNFILED = ("00", "Unfiled (needs a folder)")


def validate_rules(content: dict) -> list[str]:
    errs = [f"missing '{k}'" for k in ("kind", "version", "folders", "doc_types", "packages")
            if k not in content]
    codes = {f["code"] for f in content.get("folders", [])}
    types = {t["id"] for t in content.get("doc_types", [])}
    for t in content.get("doc_types", []):
        if t.get("folder") not in codes:
            errs.append(f"{t.get('id')}: unknown folder")
    for p in content.get("packages", []):
        for d in p.get("required", []) + p.get("optional", []):
            if d not in types:
                errs.append(f"package {p.get('id')}: unknown doc type {d}")
    return errs


def rules(db: Session) -> tuple[dict, dict]:
    return rulesets.resolve(db, "document_organizer", None)


def ensure_folders(db: Session, project_id) -> list[DocumentFolder]:
    content, _ = rules(db)
    have = {f.code: f for f in db.scalars(select(DocumentFolder).where(
        DocumentFolder.project_id == project_id))}
    for f in content["folders"]:
        if f["code"] not in have:
            have[f["code"]] = DocumentFolder(project_id=project_id, code=f["code"],
                                             name=f["name"])
            db.add(have[f["code"]])
    db.flush()
    return sorted(have.values(), key=lambda f: f.code)


def folder_name(content: dict, code: str | None) -> str:
    for f in content["folders"]:
        if f["code"] == code:
            return f"{f['code']} {f['name']}"
    return f"{UNFILED[0]} {UNFILED[1]}"


def can_read(role, doc: ProjectDocument) -> bool:
    return has_permission(role, ACCESS.get(doc.access_level, Permission.COMPLIANCE_VERIFY))


def readable(db: Session, project_id, role) -> list[ProjectDocument]:
    return [d for d in db.scalars(select(ProjectDocument).where(
        ProjectDocument.project_id == project_id, ProjectDocument.status == "active")
        .order_by(ProjectDocument.folder_code, ProjectDocument.title)) if can_read(role, d)]


def classify(content: dict, title: str, file_name: str, text: str) -> dict[str, Any]:
    """Keyword scoring: title and file name count 3, body text 1 (at most 5 per keyword)."""
    head = f"{title} {file_name}".lower()
    body = (text or "")[:200_000].lower()
    ext = Path(file_name).suffix.lower()
    scores = []
    for t in content["doc_types"]:
        hits, s = [], 0.0
        for k in t["keywords"]:
            kk = k.lower()
            n_head, n_body = head.count(kk), min(body.count(kk), 5)
            if n_head or n_body:
                hits.append(k)
                s += 3 * n_head + n_body
        if ext in t.get("extensions", []):
            hits.append(f"file type {ext}")
            s += 3
        if s:
            scores.append((s, t, hits))
    scores.sort(key=lambda x: (-x[0], x[1]["id"]))
    if not scores:
        return {"doc_type": None, "folder": None, "confidence": "none", "score": 0,
                "matched": [], "method": "keyword rules", "alternatives": []}
    top, t, hits = scores[0]
    second = scores[1][0] if len(scores) > 1 else 0.0
    conf = "high" if top >= 6 and top >= 2 * second else "medium" if top > second else "low"
    return {"doc_type": t["id"], "folder": t["folder"], "confidence": conf, "score": top,
            "matched": hits[:10], "method": "keyword rules",
            "alternatives": [{"doc_type": x[1]["id"], "score": x[0]} for x in scores[1:4]]}


def store_version(db: Session, store: ObjectStore, doc: ProjectDocument, stream: BinaryIO,
                  file_name: str, max_bytes: int, user_id, note: str | None,
                  expected_sha: str | None) -> DocumentVersion:
    obj = store.put_stream(stream, file_name, max_bytes)
    if expected_sha and expected_sha.lower() != obj.sha256:
        raise ValidationAppError("Checksum mismatch: the uploaded file is not the expected "
                                 "one", details={"expected": expected_sha,
                                                 "received": obj.sha256})
    x = ex.extract(obj.path, file_name)
    n = (db.scalar(select(func.max(DocumentVersion.version)).where(
        DocumentVersion.document_id == doc.id)) or 0) + 1
    v = DocumentVersion(document_id=doc.id, version=n, storage_uri=store.uri(obj),
                        file_name=file_name[:200],
                        media_type=mimetypes.guess_type(file_name)[0],
                        size_bytes=obj.size_bytes, sha256=obj.sha256, text=x["text"],
                        text_method=x["text_method"], extraction=x["extraction"],
                        file_metadata=x["metadata"], note=note, uploaded_by_id=user_id,
                        verify_status="verified_on_upload",
                        last_verified_at=datetime.now(UTC))
    db.add(v)
    doc.current_version, doc.updated_at = n, datetime.now(UTC)
    return v


def current(db: Session, doc: ProjectDocument) -> DocumentVersion:
    return db.scalar(select(DocumentVersion).where(
        DocumentVersion.document_id == doc.id,
        DocumentVersion.version == doc.current_version))


def version_view(v: DocumentVersion) -> dict:
    return {"version": v.version, "file_name": v.file_name, "media_type": v.media_type,
            "size_bytes": v.size_bytes, "sha256": v.sha256, "text_method": v.text_method,
            "text_chars": len(v.text or ""), "extraction": v.extraction,
            "metadata": v.file_metadata, "note": v.note,
            "uploaded_at": v.uploaded_at.isoformat(),
            "verify_status": v.verify_status,
            "last_verified_at": v.last_verified_at.isoformat() if v.last_verified_at else None}


def doc_view(db: Session, content: dict, d: ProjectDocument, versions: bool = False) -> dict:
    cur = current(db, d)
    out = {"id": str(d.id), "title": d.title, "folder_code": d.folder_code,
           "folder": folder_name(content, d.folder_code), "doc_type": d.doc_type,
           "access_level": d.access_level,
           "candidate_site_id": str(d.candidate_site_id) if d.candidate_site_id else None,
           "compliance_document_id": str(d.compliance_document_id)
           if d.compliance_document_id else None, "tags": d.tags,
           "classification": d.classification, "current_version": d.current_version,
           "current": version_view(cur) if cur else None,
           "created_at": d.created_at.isoformat(), "updated_at": d.updated_at.isoformat()}
    if versions:
        out["versions"] = [version_view(v) for v in db.scalars(select(DocumentVersion).where(
            DocumentVersion.document_id == d.id).order_by(DocumentVersion.version))]
        out["history"] = d.history
    return out


def verify(db: Session, store: ObjectStore, d: ProjectDocument) -> list[dict]:
    out = []
    for v in db.scalars(select(DocumentVersion).where(DocumentVersion.document_id == d.id)
                        .order_by(DocumentVersion.version)):
        try:
            ok = sha256_file(store.resolve(v.storage_uri)) == v.sha256
            v.verify_status = "ok" if ok else "MISMATCH"
        except FileNotFoundError:
            v.verify_status = "MISSING_FILE"
        v.last_verified_at = datetime.now(UTC)
        out.append({"version": v.version, "sha256": v.sha256, "status": v.verify_status})
    return out


def search(db: Session, project_id, role, q: str, folder: str | None = None,
           doc_type: str | None = None, limit: int = 50) -> list[dict]:
    content, _ = rules(db)
    ts = func.to_tsvector("simple", func.coalesce(DocumentVersion.text, ""))
    query = (select(ProjectDocument, DocumentVersion)
             .join(DocumentVersion, (DocumentVersion.document_id == ProjectDocument.id)
                   & (DocumentVersion.version == ProjectDocument.current_version))
             .where(ProjectDocument.project_id == project_id,
                    ProjectDocument.status == "active",
                    or_(ts.op("@@")(func.plainto_tsquery("simple", q)),
                        ProjectDocument.title.ilike(f"%{q}%"),
                        DocumentVersion.file_name.ilike(f"%{q}%"),
                        DocumentVersion.text.ilike(f"%{q}%"))))
    if folder:
        query = query.where(ProjectDocument.folder_code == folder)
    if doc_type:
        query = query.where(ProjectDocument.doc_type == doc_type)
    out = []
    for d, v in db.execute(query.order_by(ProjectDocument.updated_at.desc()).limit(limit * 2)):
        if not can_read(role, d):
            continue
        snippet = None
        m = re.search(re.escape(q), v.text or "", re.IGNORECASE)
        if m:
            a, b = max(0, m.start() - 80), min(len(v.text), m.end() + 80)
            snippet = (v.text[a:b]).replace("\n", " ")
        out.append({"id": str(d.id), "title": d.title,
                    "folder": folder_name(content, d.folder_code), "doc_type": d.doc_type,
                    "version": v.version, "file_name": v.file_name, "snippet": snippet})
        if len(out) >= limit:
            break
    return out


INDEX_COLS = ("folder", "title", "doc_type", "version", "file_name", "sha256", "size_bytes",
              "uploaded_at", "access_level", "text_method", "classification_confidence")


def index_rows(db: Session, content: dict, docs: list[ProjectDocument]) -> list[dict]:
    rows = []
    for d in docs:
        v = current(db, d)
        rows.append({"id": str(d.id), "folder": folder_name(content, d.folder_code),
                     "title": d.title, "doc_type": d.doc_type, "version": v.version,
                     "file_name": v.file_name, "sha256": v.sha256, "size_bytes": v.size_bytes,
                     "uploaded_at": v.uploaded_at.isoformat(), "access_level": d.access_level,
                     "text_method": v.text_method,
                     "classification_confidence": (d.classification or {}).get("confidence")})
    return rows


def index_csv(rows: list[dict]) -> bytes:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=INDEX_COLS, extrasaction="ignore")
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue().encode("utf-8-sig")


def package(db: Session, project_id, role, pkg_id: str) -> dict[str, Any]:
    content, meta = rules(db)
    pkg = next((p for p in content["packages"] if p["id"] == pkg_id), None)
    if pkg is None:
        raise NotFoundError("Unknown package", details={"packages": [p["id"] for p in
                                                                     content["packages"]]})
    docs = readable(db, project_id, role)
    hidden = [d for d in db.scalars(select(ProjectDocument).where(
        ProjectDocument.project_id == project_id, ProjectDocument.status == "active"))
        if not can_read(role, d)]
    names = {t["id"]: t["name"] for t in content["doc_types"]}
    items, missing = [], []
    for kind, need in (("required", pkg["required"]), ("optional", pkg["optional"])):
        for t in need:
            got = [d for d in docs if d.doc_type == t]
            if not got and kind == "required":
                restricted = any(d.doc_type == t for d in hidden)
                missing.append({"doc_type": t, "name": names[t],
                                "reason": "exists but your role cannot read it"
                                if restricted else "no document of this type uploaded"})
            items += [{"doc_type": t, "name": names[t], "requirement": kind,
                       **index_rows(db, content, [d])[0]} for d in got]
    linked = {d.compliance_document_id for d in db.scalars(select(ProjectDocument).where(
        ProjectDocument.project_id == project_id, ProjectDocument.status == "active"))}
    unattached = [{"compliance_document_id": str(c.id), "title": c.title,
                   "reference": c.reference, "rule_id": c.rule_id}
                  for c in db.scalars(select(ComplianceDocument).where(
                      ComplianceDocument.project_id == project_id)) if c.id not in linked]
    unreviewed = [i["title"] for i in items if i["classification_confidence"] in ("low", None)]
    return {"package": pkg, "rules": meta, "items": items, "missing_required": missing,
            "permission_records_without_file": unattached,
            "low_confidence_classification": unreviewed,
            "complete": not missing,
            "notice": "Package contents are assembled from uploaded files; the designation "
                      "and required list are provisional templates to be confirmed."}


def zip_bytes(db: Session, store: ObjectStore, content: dict, docs: list[ProjectDocument],
              extra: dict[str, Any] | None = None, readme: str = "") -> bytes:
    buf = io.BytesIO()
    rows = index_rows(db, content, docs)
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        seen = set()
        for d, row in zip(docs, rows, strict=True):
            v = current(db, d)
            name = f"{folder_name(content, d.folder_code)}/{v.file_name}"
            if name in seen:
                name = f"{folder_name(content, d.folder_code)}/v{v.version}_{d.id.hex[:6]}_" \
                       f"{v.file_name}"
            seen.add(name)
            row["path"] = name
            z.write(store.resolve(v.storage_uri), name)
        z.writestr("index.csv", index_csv(rows) if rows else b"")
        z.writestr("manifest.json", json.dumps({
            "generated_at": datetime.now(UTC).isoformat(), "files": rows, **(extra or {})},
            indent=2, ensure_ascii=False))
        z.writestr("README.txt", readme or "Project documents exported by JALNIVA. "
                   "Verify each file against the SHA-256 in index.csv.\n")
    return buf.getvalue()


def check_access_level(level: str) -> str:
    if level not in ACCESS:
        raise ValidationAppError(f"access_level must be one of {', '.join(ACCESS)}")
    return level


def require_editor(role, doc: ProjectDocument, user_id) -> None:
    if doc.created_by_id != user_id and not has_permission(role, Permission.COMPLIANCE_VERIFY):
        raise ForbiddenError("Only the uploader or an officer can change this document")
