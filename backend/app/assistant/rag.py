"""Retrieval over authorised project documents with pgvector.

Only active M29 documents are indexed. At query time chunks are filtered to the access
levels the asker's role may read (same rule as the document organizer) BEFORE ranking, so
restricted text never reaches the answer or a language model.
"""

from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.assistant import embed as E
from app.documents import service as docs
from app.models.assistant import DocumentChunk
from app.models.auth import Role
from app.models.documents import DocumentVersion, ProjectDocument

NOTE = (f"Retrieval uses a local lexical embedder ({E.NAME}): it matches words, not "
        "meaning. Passages are quoted from authorised documents only.")


def readable_levels(role: Role | None) -> list[str]:
    return [lvl for lvl in docs.ACCESS
            if docs.can_read(role, ProjectDocument(access_level=lvl))]


def index_project(db: Session, project_id, chunk_chars: int) -> dict[str, int]:
    """Bring the index up to date: (re)index current versions, drop stale chunks."""
    added = removed = 0
    current = {}
    for d in db.scalars(select(ProjectDocument).where(ProjectDocument.project_id == project_id,
                                                      ProjectDocument.status == "active")):
        current[d.id] = d
        have = db.scalar(select(DocumentChunk.id).where(
            DocumentChunk.document_id == d.id, DocumentChunk.version == d.current_version,
            DocumentChunk.embedder == E.NAME).limit(1))
        stale_level = db.scalar(select(DocumentChunk.id).where(
            DocumentChunk.document_id == d.id,
            DocumentChunk.access_level != d.access_level).limit(1))
        if have and not stale_level:
            continue
        removed += db.execute(delete(DocumentChunk).where(
            DocumentChunk.document_id == d.id)).rowcount or 0
        v = db.scalar(select(DocumentVersion).where(DocumentVersion.document_id == d.id,
                                                    DocumentVersion.version ==
                                                    d.current_version))
        text = f"{d.title}\n\n{(v.text if v else '') or ''}"
        for i, c in enumerate(E.chunks(text, chunk_chars)):
            db.add(DocumentChunk(project_id=project_id, document_id=d.id,
                                 version=d.current_version, chunk_no=i,
                                 access_level=d.access_level, text=c, embedder=E.NAME,
                                 embedding=E.embed(c)))
            added += 1
    orphans = db.execute(delete(DocumentChunk).where(
        DocumentChunk.project_id == project_id,
        DocumentChunk.document_id.notin_(list(current) or [None]))).rowcount or 0
    db.flush()
    return {"chunks_added": added, "chunks_removed": removed + orphans,
            "documents": len(current)}


def search(db: Session, project_id, role: Role | None, query: str, k: int
           ) -> list[dict[str, Any]]:
    levels = readable_levels(role)
    q = E.embed(query)
    dist = DocumentChunk.embedding.cosine_distance(q)
    rows = db.execute(select(DocumentChunk, ProjectDocument.title, dist.label("d")).join(
        ProjectDocument, ProjectDocument.id == DocumentChunk.document_id).where(
        DocumentChunk.project_id == project_id, DocumentChunk.access_level.in_(levels),
        ProjectDocument.status == "active").order_by(dist).limit(k)).all()
    out = []
    for c, title, d in rows:
        sim = round(1 - float(d), 3)
        if sim <= 0.05:
            continue
        out.append({"document_id": str(c.document_id), "title": title, "version": c.version,
                    "chunk": c.chunk_no, "similarity": sim, "text": c.text[:700]})
    return out
