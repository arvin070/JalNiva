"""M34 multi-agent assistant APIs: ask, conversations, agents, retrieval."""

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.agents.base import AgentContext
from app.api.deps import DB, Auth, Config, ProjectContext, require_project
from app.assistant import graph, rag
from app.assistant.embed import NAME as EMBEDDER
from app.assistant.llm import LLM
from app.core.exceptions import NotFoundError
from app.core.permissions import Permission
from app.models.assistant import AssistantConversation, AssistantMessage
from app.services import audit

router = APIRouter(tags=["assistant (multi-agent)"])
Reader = Annotated[ProjectContext, Depends(require_project(Permission.PROJECT_READ))]


@router.get("/assistant/agents")
def agents(auth: Auth, settings: Config):
    """The Orchestrator plus the eleven specialist agents, their tools and permissions."""
    return {"orchestrator": graph.ORCHESTRATOR,
            "agents": [a.describe() for a in graph.AGENTS.values()],
            "count": 1 + len(graph.AGENTS), "llm": LLM(settings).status(),
            "retrieval": {"store": "pgvector", "embedder": EMBEDDER, "note": rag.NOTE},
            "languages": ["en", "ta"]}


class AskIn(BaseModel):
    query: str = Field(min_length=2, max_length=2000)
    conversation_id: uuid.UUID | None = None
    allow_actions: bool = Field(default=False, description=(
        "Allow tools that create records (e.g. a letter draft). Nothing is ever sent, "
        "signed, approved or deleted by the assistant."))


def _conv(db, ctx, cid) -> AssistantConversation:
    c = db.get(AssistantConversation, cid)
    if c is None or c.project_id != ctx.project.id or c.user_id != ctx.auth.user.id:
        raise NotFoundError("Conversation not found")
    return c


def _msg(m: AssistantMessage) -> dict:
    return {"id": str(m.id), "seq": m.seq, "role": m.role, "language": m.language,
            "content": m.content, "output": m.output, "trace": m.trace,
            "created_at": m.created_at.isoformat()}


@router.post("/projects/{project_id}/assistant/ask")
def ask(body: AskIn, request: Request, ctx: Reader, db: DB, settings: Config):
    conv = _conv(db, ctx, body.conversation_id) if body.conversation_id else None
    if conv is None:
        conv = AssistantConversation(project_id=ctx.project.id, user_id=ctx.auth.user.id,
                                     title=body.query[:120])
        db.add(conv)
        db.flush()
    seq = (db.scalar(select(func.max(AssistantMessage.seq)).where(
        AssistantMessage.conversation_id == conv.id)) or 0)
    actx = AgentContext(db, ctx.project.id, ctx.auth.user.id, settings, role=ctx.role,
                        project_ctx=ctx)
    st = graph.ask(actx, body.query, body.allow_actions)
    output = {"intent": st["intent"], "intent_source": st["intent_source"],
              "entities": {k: v for k, v in st["entities"].items() if not k.startswith("_")},
              "data": [{"agent": r["agent"], "tool": r["tool"], "ok": r["ok"],
                        "answer": r["output"].get("answer") if r["ok"] else None,
                        "error": r.get("error")} for r in st["results"]],
              "retrieval": st.get("retrieval", []), "citations": st["citations"],
              "warnings": st["warnings"], "verification": st["verification"], "llm": st["llm"],
              "actions_taken": [f"{r['agent']}.{r['tool']}" for r in st["results"]
                                if r["ok"] and graph.AGENTS[r["agent"]].tools[r["tool"]].writes]}
    db.add(AssistantMessage(conversation_id=conv.id, seq=seq + 1, role="user",
                            language=st["language"], content=body.query, output={}, trace=[]))
    m = AssistantMessage(conversation_id=conv.id, seq=seq + 2, role="assistant",
                         language=st["language"], content=st["answer"], output=output,
                         trace=st["trace"])
    db.add(m)
    conv.updated_at = datetime.now(UTC)
    audit.record(db, "assistant.ask", actor=ctx.auth.user, request=request,
                 entity_type="assistant_conversation", entity_id=conv.id,
                 project_id=ctx.project.id, organization_id=ctx.project.organization_id,
                 details={"intent": st["intent"], "actions": output["actions_taken"],
                          "verified": st["verification"]["passed"]})
    db.commit()
    return {"conversation_id": str(conv.id), "message": _msg(m)}


@router.get("/projects/{project_id}/assistant/conversations")
def conversations(ctx: Reader, db: DB):
    return [{"id": str(c.id), "title": c.title, "updated_at": c.updated_at.isoformat()}
            for c in db.scalars(select(AssistantConversation).where(
                AssistantConversation.project_id == ctx.project.id,
                AssistantConversation.user_id == ctx.auth.user.id)
                .order_by(AssistantConversation.updated_at.desc()))]


@router.get("/projects/{project_id}/assistant/conversations/{conversation_id}")
def conversation(conversation_id: uuid.UUID, ctx: Reader, db: DB):
    c = _conv(db, ctx, conversation_id)
    return {"id": str(c.id), "title": c.title, "messages": [_msg(m) for m in db.scalars(
        select(AssistantMessage).where(AssistantMessage.conversation_id == c.id)
        .order_by(AssistantMessage.seq))]}


@router.post("/projects/{project_id}/assistant/index")
def reindex(request: Request, ctx: Annotated[ProjectContext, Depends(
        require_project(Permission.DOCUMENT_UPLOAD))], db: DB, settings: Config):
    stats = rag.index_project(db, ctx.project.id, settings.rag_chunk_chars)
    audit.record(db, "assistant.index", actor=ctx.auth.user, request=request,
                 project_id=ctx.project.id, organization_id=ctx.project.organization_id,
                 details=stats)
    db.commit()
    return {**stats, "embedder": EMBEDDER}


@router.get("/projects/{project_id}/assistant/search")
def search(q: str, ctx: Reader, db: DB, settings: Config):
    rag.index_project(db, ctx.project.id, settings.rag_chunk_chars)
    db.commit()
    return {"results": rag.search(db, ctx.project.id, ctx.role, q, settings.rag_top_k),
            "note": rag.NOTE}
