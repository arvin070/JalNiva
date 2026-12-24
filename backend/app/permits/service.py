"""M31 permission and approval management: cases, transitions, evidence, dashboards.

Separation that is enforced throughout:
- `stage` is the internal workflow position, labelled as such;
- `official_status` comes ONLY from a decision recorded with an attached order document
  and verified by a different officer whose check of the evidence checksums passed.
"""

import uuid
from collections import defaultdict
from datetime import UTC, date, datetime
from typing import Any, BinaryIO

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictError, ForbiddenError, NotFoundError, ValidationAppError
from app.core.permissions import OVERSIGHT_ROLES, Permission, has_permission
from app.documents import service as docs
from app.ingest.storage import ObjectStore, sha256_file
from app.models.auth import Membership, Role, User
from app.models.compliance import ComplianceDocument, ComplianceVerification
from app.models.documents import DocumentVersion, ProjectDocument
from app.models.permits import PermitCase, PermitEvent, PermitEvidence, PermitReminder
from app.models.project import Project, ProjectMember
from app.permits import workflow as wf
from app.services import rulesets

NOTICE = ("Workflow stages are internal tracking only. A permission is shown as officially "
          "decided only when the decision was recorded with an attached order document and "
          "verified by a different officer against that evidence. Nothing here is a "
          "government decision, legal advice or a substitute for the issuing authority's "
          "own records.")
NO_DECISION = {"status": "no_official_decision_on_record",
               "basis": "No verified decision with supporting evidence has been recorded"}


def now() -> datetime:
    return datetime.now(UTC)


# ---------------------------------------------------------------------------- lookups

def rule_of(db: Session, version: str, rule_id: str) -> dict:
    reg, meta = rulesets.resolve(db, "permission_registry", version)
    rule = next((r for r in reg["rules"] if r["id"] == rule_id), None)
    if rule is None:
        raise ValidationAppError(f"Rule {rule_id} is not in registry {meta['version']}")
    return rule


def get_case(db: Session, project_id, case_id, lock: bool = False) -> PermitCase:
    q = select(PermitCase).where(PermitCase.id == case_id, PermitCase.project_id == project_id)
    c = db.scalar(q.with_for_update() if lock else q)
    if c is None:
        raise NotFoundError("Permission case not found")
    return c


def member_role(db: Session, project: Project, user_id) -> Role | None:
    m = db.scalar(select(Membership).where(Membership.user_id == user_id,
                                           Membership.organization_id == project.organization_id,
                                           Membership.is_active.is_(True)))
    if m is None:
        return None
    if m.role in OVERSIGHT_ROLES:
        return m.role
    return db.scalar(select(ProjectMember.role).where(ProjectMember.project_id == project.id,
                                                      ProjectMember.user_id == user_id))


def open_case_for(db: Session, project_id, candidate_id, rule_id) -> PermitCase | None:
    return db.scalar(select(PermitCase).where(
        PermitCase.project_id == project_id, PermitCase.rule_id == rule_id,
        PermitCase.candidate_site_id.is_(None) if candidate_id is None
        else PermitCase.candidate_site_id == candidate_id,
        PermitCase.stage != "withdrawn").order_by(PermitCase.created_at.desc()))


# ---------------------------------------------------------------------------- events

def append_event(db: Session, case: PermitCase, action: str, to_stage: str | None,
                 actor: User | None, role: Role | None, payload: dict[str, Any]) -> PermitEvent:
    """Caller holds the case row lock. The event is immutable once inserted."""
    at = now()
    frm = case.stage
    to = to_stage or case.stage
    seq = case.last_event_seq + 1
    body = wf.event_body(case.id, seq, action, frm if action != "opened" else None, to,
                         actor.id if actor else None, at, payload)
    h = wf.chain_hash(case.last_event_hash, body)
    ev = PermitEvent(case_id=case.id, project_id=case.project_id, seq=seq, action=action,
                     from_stage=body["from"], to_stage=to,
                     actor_id=actor.id if actor else None,
                     actor_role=role.value if role else None, occurred_at=at,
                     payload=payload, prev_hash=case.last_event_hash, hash=h)
    db.add(ev)
    case.last_event_seq, case.last_event_hash, case.updated_at = seq, h, at
    if to != frm:
        case.stage, case.stage_since = to, at
    return ev


def events(db: Session, case_id) -> list[PermitEvent]:
    return list(db.scalars(select(PermitEvent).where(PermitEvent.case_id == case_id)
                           .order_by(PermitEvent.seq)))


def event_view(e: PermitEvent) -> dict:
    return {"seq": e.seq, "action": e.action, "from_stage": e.from_stage,
            "to_stage": e.to_stage, "actor_id": str(e.actor_id) if e.actor_id else None,
            "actor_role": e.actor_role, "occurred_at": e.occurred_at.isoformat(),
            "payload": e.payload, "hash": e.hash}


def chain_status(db: Session, case: PermitCase) -> dict:
    evs = [{"case_id": e.case_id, "seq": e.seq, "action": e.action,
            "from_stage": e.from_stage, "to_stage": e.to_stage, "actor_id": e.actor_id,
            "occurred_at": e.occurred_at, "payload": e.payload, "prev_hash": e.prev_hash,
            "hash": e.hash} for e in events(db, case.id)]
    out = wf.verify_chain(evs)
    if out["intact"] and out["head"] != case.last_event_hash:
        return {"intact": False, "reason": "case head does not match the last event"}
    return out


# ---------------------------------------------------------------------------- creation

def create_case(db: Session, project: Project, version: str, rule: dict, candidate_id,
                applicability: str, rule_deps: list[str], actor: User, role: Role,
                note: str | None = None) -> PermitCase:
    if open_case_for(db, project.id, candidate_id, rule["id"]):
        raise ConflictError(f"An open case already exists for {rule['id']} in this scope")
    c = PermitCase(project_id=project.id, candidate_site_id=candidate_id,
                   registry_version=version, rule_id=rule["id"], title=rule["title"],
                   department=rule["department"],
                   authority_designation=rule["officer_designation"],
                   applicability=applicability, stage="preparing", stage_since=now(),
                   rule_dependencies=rule_deps, extra_dependencies=[], deadline_sources={},
                   created_by_id=actor.id, last_event_seq=0, last_event_hash="0" * 64,
                   cycle=0)
    db.add(c)
    db.flush()
    append_event(db, c, "opened", "preparing", actor, role, {
        "rule_id": rule["id"], "registry_version": version, "applicability": applicability,
        "rule_status": rule["status"], "rule_dependencies": rule_deps, "note": note})
    return c


# ---------------------------------------------------------------------------- evidence

def latest_evidence(db: Session, case_id) -> list[PermitEvidence]:
    return list(db.scalars(select(PermitEvidence).where(PermitEvidence.case_id == case_id)
                           .order_by(PermitEvidence.linked_at)))


def evidence_view(db: Session, e: PermitEvidence) -> dict:
    d = db.get(ProjectDocument, e.document_id)
    return {"id": str(e.id), "purpose": e.purpose, "requirement_id": e.requirement_id,
            "document_id": str(e.document_id), "title": d.title if d else None,
            "version": e.version, "sha256": e.sha256, "note": e.note,
            "event_seq": e.event_seq, "linked_at": e.linked_at.isoformat()}


def pin(db: Session, case: PermitCase, role: Role, document_id, version: int | None,
        purpose: str, requirement_id: str | None, note: str | None, actor: User,
        event_seq: int | None) -> PermitEvidence:
    if purpose not in wf.EVIDENCE_PURPOSES:
        raise ValidationAppError(f"purpose must be one of {wf.EVIDENCE_PURPOSES}")
    d = db.get(ProjectDocument, document_id)
    if d is None or d.project_id != case.project_id or d.status != "active":
        raise ValidationAppError("Document not found in this project")
    if not docs.can_read(role, d):
        raise ForbiddenError("You cannot cite a document you are not allowed to read")
    v = db.scalar(select(DocumentVersion).where(DocumentVersion.document_id == d.id,
                                                DocumentVersion.version ==
                                                (version or d.current_version)))
    if v is None:
        raise ValidationAppError("That document version does not exist")
    if v.verify_status in ("MISMATCH", "MISSING_FILE"):
        raise ValidationAppError(f"Document version failed its checksum check "
                                 f"({v.verify_status}); it cannot be used as evidence")
    if purpose == "required_document":
        rule = rule_of(db, case.registry_version, case.rule_id)
        if requirement_id not in {x["id"] for x in rule["required_documents"]}:
            raise ValidationAppError(f"'{requirement_id}' is not a document required by "
                                     f"{case.rule_id}")
    e = PermitEvidence(case_id=case.id, purpose=purpose, requirement_id=requirement_id,
                       document_id=d.id, version=v.version, sha256=v.sha256, note=note,
                       event_seq=event_seq, linked_by_id=actor.id)
    db.add(e)
    return e


def upload_document(db: Session, store: ObjectStore, project_id, role: Role, actor: User,
                    stream: BinaryIO, file_name: str, title: str, purpose: str,
                    max_bytes: int) -> ProjectDocument:
    """File a new evidence document in the M29 organizer (folder by purpose)."""
    if purpose not in wf.EVIDENCE_PURPOSES:
        raise ValidationAppError(f"purpose must be one of {wf.EVIDENCE_PURPOSES}")
    content, _ = docs.rules(db)
    docs.ensure_folders(db, project_id)
    folder = wf.PURPOSE_FOLDER[purpose]
    fdef = next(f for f in content["folders"] if f["code"] == folder)
    dtype = next((t["id"] for t in content["doc_types"] if t["folder"] == folder), None)
    d = ProjectDocument(project_id=project_id, title=title, folder_code=folder,
                        doc_type=dtype, tags=["permit-evidence", purpose],
                        access_level=docs.check_access_level(
                            fdef.get("default_access", "project")),
                        created_by_id=actor.id, history=[])
    if not docs.can_read(role, d):
        raise ForbiddenError("You cannot upload to a folder you cannot read")
    db.add(d)
    db.flush()
    v = docs.store_version(db, store, d, stream, file_name, max_bytes, actor.id,
                           f"permit evidence: {purpose}", None)
    d.classification = docs.classify(content, title, v.file_name, v.text or "")
    d.history = [{"at": now().isoformat(), "by": str(actor.id), "action": "uploaded",
                  "version": 1, "filed_by": "permit workflow"}]
    return d


def check_evidence(db: Session, store: ObjectStore, items: list[PermitEvidence]
                   ) -> list[dict]:
    """Recompute each pinned file's checksum now."""
    out = []
    for e in items:
        v = db.scalar(select(DocumentVersion).where(DocumentVersion.document_id ==
                                                    e.document_id,
                                                    DocumentVersion.version == e.version))
        if v is None:
            st = "MISSING_VERSION"
        else:
            try:
                st = "ok" if sha256_file(store.resolve(v.storage_uri)) == e.sha256 \
                    else "MISMATCH"
            except FileNotFoundError:
                st = "MISSING_FILE"
        out.append({"evidence_id": str(e.id), "purpose": e.purpose,
                    "document_id": str(e.document_id), "version": e.version,
                    "sha256": e.sha256, "status": st})
    return out


# ---------------------------------------------------------------------------- derived state

def requirements(db: Session, case: PermitCase, evidence: list[PermitEvidence]
                 ) -> list[dict]:
    rule = rule_of(db, case.registry_version, case.rule_id)
    m18 = list(db.scalars(select(ComplianceDocument).where(
        ComplianceDocument.project_id == case.project_id,
        ComplianceDocument.rule_id == case.rule_id,
        or_(ComplianceDocument.candidate_site_id == case.candidate_site_id,
            ComplianceDocument.candidate_site_id.is_(None)))))
    out = []
    for r in rule["required_documents"]:
        files = [e for e in evidence if e.purpose == "required_document"
                 and e.requirement_id == r["id"]]
        regs = [x for x in m18 if x.document_id == r["id"]]
        if files:
            st, basis = "attached", {"evidence_id": str(files[-1].id),
                                     "document_id": str(files[-1].document_id),
                                     "version": files[-1].version}
        elif regs:
            st, basis = "registered_reference_only", {"m18_document_id": str(regs[-1].id),
                                                      "reference": regs[-1].reference}
        else:
            st, basis = "missing", None
        out.append({"id": r["id"], "name": r["name"], "status": st, "basis": basis})
    return out


def _m18_latest(db: Session, case_like_project, candidate_id, rule_id):
    return db.scalar(select(ComplianceVerification).where(
        ComplianceVerification.project_id == case_like_project,
        ComplianceVerification.rule_id == rule_id,
        or_(ComplianceVerification.candidate_site_id == candidate_id,
            ComplianceVerification.candidate_site_id.is_(None)))
        .order_by(ComplianceVerification.verified_at.desc()))


def satisfied(case: PermitCase) -> bool:
    return case.stage == "decision_verified" and bool(case.decision) and \
        case.decision.get("outcome") in wf.SATISFIED


def dependencies(db: Session, case: PermitCase) -> list[dict]:
    out = []
    for rid in case.rule_dependencies:
        dep = open_case_for(db, case.project_id, case.candidate_site_id, rid) or (
            open_case_for(db, case.project_id, None, rid) if case.candidate_site_id else None)
        if dep is not None and satisfied(dep):
            out.append({"rule_id": rid, "case_id": str(dep.id), "status": "satisfied",
                        "basis": "verified decision in case"})
            continue
        v = _m18_latest(db, case.project_id, case.candidate_site_id, rid)
        if v is not None and v.status in ("verified_obtained", "verified_not_required"):
            out.append({"rule_id": rid, "case_id": str(dep.id) if dep else None,
                        "status": "satisfied",
                        "basis": f"M18 officer verification ({v.evidence_reference})"})
            continue
        out.append({"rule_id": rid, "case_id": str(dep.id) if dep else None,
                    "status": "unsatisfied",
                    "stage": dep.stage if dep else None,
                    "basis": "no case opened" if dep is None else f"case at '{dep.stage}'"})
    for cid in case.extra_dependencies:
        dep = db.get(PermitCase, uuid.UUID(cid))
        ok = dep is not None and satisfied(dep)
        out.append({"rule_id": dep.rule_id if dep else None, "case_id": cid,
                    "status": "satisfied" if ok else "unsatisfied",
                    "stage": dep.stage if dep else None,
                    "basis": "manual dependency"})
    return out


def official_status(case: PermitCase, evidence: list[PermitEvidence]) -> dict:
    d = case.decision or {}
    if case.stage == "decision_verified" and d:
        return {"status": d["outcome"], "basis": "decision order recorded with evidence and "
                "verified by a different officer",
                "order_reference": d["order_reference"], "order_date": d["order_date"],
                "issuing_officer_designation": d["issuing_officer_designation"],
                "conditions": d.get("conditions") or [], "valid_until": d.get("valid_until"),
                "verified_by": d.get("verified_by"), "verified_at": d.get("verified_at"),
                "evidence": [str(e.id) for e in evidence if e.purpose == "decision_order"]}
    if case.stage == "decision_recorded":
        return {**NO_DECISION, "status": "recorded_decision_awaiting_verification",
                "warning": "A decision has been entered but not yet verified against its "
                           "evidence; do not treat it as official"}
    return dict(NO_DECISION)


def due_date(case: PermitCase) -> tuple[str | None, date | None]:
    if case.stage in ("preparing", "internal_review", "returned", "ready_to_submit"):
        return "submission target", case.target_submission_on
    if case.stage in wf.WITH_DEPARTMENT:
        return "follow up with department", case.response_due_on
    if case.stage == "objection":
        return "objection response", case.objection_response_due_on
    return None, None


def days_in_stage(case: PermitCase, as_of: date) -> int:
    return max(0, (as_of - case.stage_since.date()).days)


def case_view(db: Session, case: PermitCase, as_of: date, full: bool = False) -> dict:
    ev = latest_evidence(db, case.id)
    req = requirements(db, case, ev)
    deps = dependencies(db, case)
    what, due = due_date(case)
    out = {"id": str(case.id), "rule_id": case.rule_id, "title": case.title,
           "registry_version": case.registry_version,
           "candidate_site_id": str(case.candidate_site_id) if case.candidate_site_id
           else None, "department": case.department,
           "authority_designation": case.authority_designation,
           "authority_office": case.authority_office, "applicability": case.applicability,
           "internal_stage": case.stage, "internal_stage_label": wf.STAGES[case.stage],
           "official_status": official_status(case, ev),
           "days_in_stage": days_in_stage(case, as_of), "cycle": case.cycle,
           "assignee_id": str(case.assignee_id) if case.assignee_id else None,
           "reviewer_id": str(case.reviewer_id) if case.reviewer_id else None,
           "deadlines": {"target_submission_on": _d(case.target_submission_on),
                         "response_due_on": _d(case.response_due_on),
                         "objection_response_due_on": _d(case.objection_response_due_on),
                         "sources": case.deadline_sources},
           "next_deadline": {"what": what, "on": _d(due),
                             "overdue": bool(due and due < as_of)} if what else None,
           "required_documents": req,
           "missing_documents": [r for r in req if r["status"] == "missing"],
           "dependencies": deps,
           "blocked_by": [d for d in deps if d["status"] == "unsatisfied"],
           "submission": case.submission, "objection": case.objection,
           "decision": case.decision, "updated_at": case.updated_at.isoformat(),
           "notice": NOTICE}
    if full:
        out["evidence"] = [evidence_view(db, e) for e in ev]
        out["history"] = [event_view(e) for e in events(db, case.id)]
        out["chain"] = chain_status(db, case)
    return out


def _d(x: date | None) -> str | None:
    return x.isoformat() if x else None


# ---------------------------------------------------------------------------- transitions

def _need(body: dict, *keys: str) -> None:
    miss = [k for k in keys if body.get(k) in (None, "", [])]
    if miss:
        raise ValidationAppError(f"Required for this action: {miss}")


def _past(d: date, what: str) -> None:
    if d > date.today():
        raise ValidationAppError(f"{what} cannot be in the future")


def _last_actor(db: Session, case: PermitCase, action: str):
    return db.scalar(select(PermitEvent.actor_id).where(
        PermitEvent.case_id == case.id, PermitEvent.action == action)
        .order_by(PermitEvent.seq.desc()))


def _dep_case_ids(db: Session, case: PermitCase) -> list[str]:
    """Case ids this case waits on: manual ones plus registry prerequisites with a case."""
    ids = list(case.extra_dependencies)
    for rid in case.rule_dependencies:
        dep = open_case_for(db, case.project_id, case.candidate_site_id, rid) or (
            open_case_for(db, case.project_id, None, rid) if case.candidate_site_id else None)
        if dep is not None:
            ids.append(str(dep.id))
    return ids


def _graph_has_cycle(db: Session, case: PermitCase, extra: list[str]) -> bool:
    """Would `case` waiting on `extra` (plus its registry prerequisites) close a loop?"""
    seen: set[str] = set()
    stack = list(extra)
    while stack:
        cid = stack.pop()
        if cid == str(case.id):
            return True
        if cid in seen:
            continue
        seen.add(cid)
        dep = db.get(PermitCase, uuid.UUID(cid))
        if dep is not None:
            stack.extend(_dep_case_ids(db, dep))
    return False


def apply(db: Session, store: ObjectStore, project: Project, case: PermitCase, action: str,
          body: dict[str, Any], actor: User, role: Role) -> PermitEvent:
    """Validate and apply one action. Raises before writing anything on failure."""
    try:
        to, perm = wf.check(action, case.stage)
    except ValueError as exc:
        raise ValidationAppError(str(exc)) from exc
    if not has_permission(role, perm):
        raise ForbiddenError(f"'{action}' needs the {perm.value} permission")
    payload: dict[str, Any] = {k: v for k, v in body.items() if v not in (None, [], "")}
    for k, v in list(payload.items()):
        if isinstance(v, date):
            payload[k] = v.isoformat()
    evid_specs: list[tuple[dict, str]] = []
    ev_purpose = {"record_submission": "acknowledgement",
                  "record_department_verification": "department_note",
                  "record_objection": "objection_letter", "record_resubmission": "response",
                  "record_decision": "decision_order"}.get(action)

    if action == "submit_for_review":
        missing = [r for r in requirements(db, case, latest_evidence(db, case.id))
                   if r["status"] == "missing"]
        if missing:
            raise ValidationAppError("Required documents are missing; attach or register "
                                     "them first", details={"missing": missing})
    elif action in ("approve_internal", "return_internal"):
        prep = _last_actor(db, case, "submit_for_review")
        if prep == actor.id:
            raise ForbiddenError("The internal reviewer must be a different person from "
                                 "the one who sent the case for review")
        if case.reviewer_id and case.reviewer_id != actor.id:
            raise ForbiddenError("Only the assigned reviewer can review this case")
        if action == "return_internal":
            _need(body, "remarks")
    elif action == "record_submission":
        _need(body, "submitted_on", "reference")
        _past(body["submitted_on"], "submitted_on")
        blocked = [d for d in dependencies(db, case) if d["status"] == "unsatisfied"]
        if blocked:
            if not body.get("dependency_override_reason"):
                raise ValidationAppError("Prerequisite permissions are not yet verified",
                                         details={"blocked_by": blocked})
            if not has_permission(role, Permission.COMPLIANCE_VERIFY):
                raise ForbiddenError("Only an officer can submit ahead of prerequisites")
            payload["dependencies_overridden"] = blocked
        case.cycle += 1
        case.submission = {"cycle": case.cycle, "submitted_on": payload["submitted_on"],
                           "reference": body["reference"],
                           "office": body.get("office") or case.authority_office,
                           "mode": body.get("mode"), "recorded_by": str(actor.id),
                           "acknowledgement": "evidence attached"
                           if body.get("evidence") else "reference only (no file attached)"}
        case.objection = None
        if body.get("response_due_on"):
            _need(body, "deadline_source")
            case.response_due_on = body["response_due_on"]
            case.deadline_sources = {**case.deadline_sources,
                                     "response_due_on": body["deadline_source"]}
    elif action == "record_department_verification":
        _need(body, "event_date", "summary")
        _past(body["event_date"], "event_date")
    elif action == "record_objection":
        _need(body, "received_on", "reference", "summary")
        _past(body["received_on"], "received_on")
        case.objection = {"received_on": payload["received_on"],
                          "reference": body["reference"], "summary": body["summary"],
                          "cycle": case.cycle, "evidence": "attached" if body.get("evidence")
                          else "reference only (no file attached)"}
        if body.get("response_due_on"):
            _need(body, "deadline_source")
            case.objection_response_due_on = body["response_due_on"]
            case.deadline_sources = {**case.deadline_sources,
                                     "objection_response_due_on": body["deadline_source"]}
    elif action == "revise_documents":
        _need(body, "remarks")
    elif action == "record_resubmission":
        _need(body, "submitted_on", "reference", "summary")
        _past(body["submitted_on"], "submitted_on")
        case.cycle += 1
        payload["answered_objection"] = case.objection
        case.submission = {"cycle": case.cycle, "submitted_on": payload["submitted_on"],
                           "reference": body["reference"], "response_to_objection":
                           body["summary"], "recorded_by": str(actor.id),
                           "office": body.get("office") or case.authority_office}
        case.objection, case.objection_response_due_on = None, None
    elif action == "record_decision":
        _need(body, "outcome", "order_reference", "order_date",
              "issuing_officer_designation", "evidence")
        if body["outcome"] not in wf.OUTCOMES:
            raise ValidationAppError(f"outcome must be one of {wf.OUTCOMES}")
        if body["outcome"] == "granted_with_conditions" and not body.get("conditions"):
            raise ValidationAppError("List the conditions of a conditional grant")
        _past(body["order_date"], "order_date")
        case.decision = {"outcome": body["outcome"], "order_reference": body["order_reference"],
                         "order_date": payload["order_date"],
                         "issuing_officer_designation": body["issuing_officer_designation"],
                         "conditions": body.get("conditions") or [],
                         "valid_until": payload.get("valid_until"),
                         "recorded_by": str(actor.id), "recorded_at": now().isoformat(),
                         "previous_stage": case.stage}
    elif action == "verify_decision":
        _need(body, "officer_designation")
        d = case.decision or {}
        if d.get("recorded_by") == str(actor.id):
            raise ForbiddenError("The decision must be verified by a different person from "
                                 "the one who recorded it")
        orders = [e for e in latest_evidence(db, case.id) if e.purpose == "decision_order"]
        checks = check_evidence(db, store, orders)
        if not orders or any(c["status"] != "ok" for c in checks):
            raise ValidationAppError("Decision evidence is missing or failed its checksum "
                                     "check; it cannot be verified", details={"checks": checks})
        payload["evidence_checks"] = checks
        v = ComplianceVerification(
            project_id=case.project_id, candidate_site_id=case.candidate_site_id,
            registry_version=case.registry_version, rule_id=case.rule_id,
            status=wf.TO_M18[d["outcome"]], officer_designation=body["officer_designation"],
            evidence_reference=f"{d['order_reference']} dated {d['order_date']}"[:300],
            notes=f"Verified in permission case {case.id}; " + (body.get("remarks") or ""),
            verified_by_id=actor.id)
        db.add(v)
        db.flush()
        case.compliance_verification_id = v.id
        case.decision = {**d, "verified_by": str(actor.id), "verified_at": now().isoformat(),
                         "verifier_designation": body["officer_designation"]}
        payload["compliance_verification_id"] = str(v.id)
    elif action == "reject_decision_record":
        _need(body, "remarks")
        payload["rejected_decision"] = case.decision
        to = (case.decision or {}).get("previous_stage") or "submitted"
        case.decision = None
    elif action == "reopen":
        _need(body, "remarks", "reference", "officer_designation")
        v = ComplianceVerification(
            project_id=case.project_id, candidate_site_id=case.candidate_site_id,
            registry_version=case.registry_version, rule_id=case.rule_id,
            status="information_requested", officer_designation=body["officer_designation"],
            evidence_reference=body["reference"][:300],
            notes=f"Permission case {case.id} reopened: {body['remarks']}",
            verified_by_id=actor.id)
        db.add(v)
        db.flush()
        payload["previous_decision"] = case.decision
        payload["compliance_verification_id"] = str(v.id)
        case.decision, case.compliance_verification_id = None, v.id
    elif action == "withdraw":
        _need(body, "remarks")
    elif action == "assign":
        for key, need in (("assignee_id", Permission.PERMIT_MANAGE),
                          ("reviewer_id", Permission.PERMIT_REVIEW)):
            if body.get(key):
                r = member_role(db, project, body[key])
                if not has_permission(r, need):
                    raise ValidationAppError(f"{key} must be a project member holding "
                                             f"{need.value}")
                setattr(case, key, uuid.UUID(str(body[key])))
                payload[key] = str(body[key])
        for key in ("authority_designation", "authority_office"):
            if body.get(key):
                setattr(case, key, body[key])
        if not any(body.get(k) for k in ("assignee_id", "reviewer_id",
                                          "authority_designation", "authority_office")):
            raise ValidationAppError("Nothing to assign")
    elif action == "set_deadlines":
        keys = [k for k in ("target_submission_on", "response_due_on",
                            "objection_response_due_on") if body.get(k)]
        if not keys:
            raise ValidationAppError("No deadline given")
        _need(body, "deadline_source")
        for k in keys:
            setattr(case, k, body[k])
            case.deadline_sources = {**case.deadline_sources, k: body["deadline_source"]}
    elif action == "set_dependencies":
        rule = rule_of(db, case.registry_version, case.rule_id)
        if "rule_dependencies" in body and body["rule_dependencies"] is not None:
            new = list(body["rule_dependencies"])
            bad = set(new) - set(rule.get("depends_on", []))
            if bad:
                raise ValidationAppError(f"{sorted(bad)} are not prerequisites of "
                                         f"{case.rule_id} in the registry")
            if set(case.rule_dependencies) - set(new):
                _need(body, "remarks")
            case.rule_dependencies = new
        if "extra_dependencies" in body and body["extra_dependencies"] is not None:
            extra = [str(x) for x in body["extra_dependencies"]]
            for cid in extra:
                dep = db.get(PermitCase, uuid.UUID(cid))
                if dep is None or dep.project_id != case.project_id or dep.id == case.id:
                    raise ValidationAppError(f"Case {cid} is not another case of this "
                                             "project")
            if _graph_has_cycle(db, case, extra):
                raise ValidationAppError("These dependencies would form a cycle")
            case.extra_dependencies = extra
            payload["extra_dependencies"] = extra
    elif action == "link_evidence":
        _need(body, "evidence")
    elif action == "remark":
        _need(body, "remarks")

    for spec in body.get("evidence") or []:
        evid_specs.append((spec, spec.get("purpose") or ev_purpose or "other"))
    payload.pop("evidence", None)
    if evid_specs:
        payload["evidence"] = [{"document_id": str(s["document_id"]),
                                "version": s.get("version"), "purpose": p,
                                "requirement_id": s.get("requirement_id")}
                               for s, p in evid_specs]
    if action == "record_decision" and not any(p == "decision_order" for _, p in evid_specs):
        raise ValidationAppError("A decision needs at least one decision_order document")
    ev = append_event(db, case, action, to, actor, role, payload)
    for spec, purpose in evid_specs:
        pin(db, case, role, spec["document_id"], spec.get("version"), purpose,
            spec.get("requirement_id"), spec.get("note"), actor, ev.seq)
    return ev


# ---------------------------------------------------------------------------- reminders

def reminders(db: Session, project_id, as_of: date, lead_days: int,
              user_id=None) -> list[dict]:
    out = []
    for c in db.scalars(select(PermitCase).where(PermitCase.project_id == project_id,
                                                 PermitCase.stage.in_(wf.OPEN))):
        what, due = due_date(c)
        rec = str(c.assignee_id) if c.assignee_id else None
        base = {"case_id": str(c.id), "rule_id": c.rule_id, "title": c.title,
                "department": c.department, "internal_stage": c.stage, "recipient_id": rec}
        if due is not None:
            left = (due - as_of).days
            if left < 0:
                out.append({**base, "kind": "deadline", "level": "overdue", "what": what,
                            "due_on": due.isoformat(), "days": left})
            elif left <= lead_days:
                out.append({**base, "kind": "deadline", "level": "due_soon", "what": what,
                            "due_on": due.isoformat(), "days": left})
        elif what:
            out.append({**base, "kind": "deadline", "level": "no_date", "what": what,
                        "due_on": None, "days": None,
                        "message": f"No date set for: {what}"})
        if c.stage == "decision_recorded":
            out.append({**base, "kind": "verification", "level": "action_needed",
                        "what": "officer verification of the recorded decision",
                        "due_on": None, "days": days_in_stage(c, as_of),
                        "recipient_id": None})
        if c.stage == "internal_review":
            out.append({**base, "kind": "review", "level": "action_needed",
                        "what": "internal review", "due_on": None,
                        "days": days_in_stage(c, as_of),
                        "recipient_id": str(c.reviewer_id) if c.reviewer_id else None})
    for r, c in db.execute(select(PermitReminder, PermitCase).join(
            PermitCase, PermitReminder.case_id == PermitCase.id).where(
            PermitCase.project_id == project_id, PermitReminder.dismissed_at.is_(None))):
        left = (r.remind_on - as_of).days
        if left <= lead_days:
            out.append({"case_id": str(c.id), "rule_id": c.rule_id, "title": c.title,
                        "department": c.department, "internal_stage": c.stage,
                        "recipient_id": str(r.recipient_id) if r.recipient_id else None,
                        "kind": "manual", "reminder_id": str(r.id),
                        "level": "overdue" if left < 0 else "due_soon", "what": r.note,
                        "due_on": r.remind_on.isoformat(), "days": left})
    if user_id is not None:
        out = [x for x in out if x["recipient_id"] in (str(user_id), None)]
    rank = {"overdue": 0, "action_needed": 1, "due_soon": 2, "no_date": 3}
    out.sort(key=lambda x: (rank[x["level"]], x["days"] if x["days"] is not None else 0,
                            x["rule_id"]))
    return out


# ---------------------------------------------------------------------------- dashboard

def dashboard(db: Session, project_id, as_of: date) -> dict:
    cases = list(db.scalars(select(PermitCase).where(PermitCase.project_id == project_id)
                            .order_by(PermitCase.created_at)))
    views = {str(c.id): case_view(db, c, as_of) for c in cases}
    open_ = [views[str(c.id)] for c in cases if c.stage in wf.OPEN]
    by_stage: dict[str, list] = defaultdict(list)
    for v in open_:
        by_stage[v["internal_stage"]].append(v["days_in_stage"])
    # how many open cases each unsatisfied case holds up, directly or through others
    dependents: dict[str, set[str]] = defaultdict(set)
    for v in open_:
        for d in v["blocked_by"]:
            if d["case_id"]:
                dependents[d["case_id"]].add(v["id"])

    def reach(cid: str, seen: set[str]) -> set[str]:
        for x in dependents.get(cid, ()):
            if x not in seen:
                seen.add(x)
                reach(x, seen)
        return seen

    blocking = sorted(({"case_id": cid, "rule_id": views[cid]["rule_id"],
                        "department": views[cid]["department"],
                        "internal_stage": views[cid]["internal_stage"],
                        "holds_up": len(reach(cid, set()))}
                       for cid in dependents if cid in views),
                      key=lambda x: (-x["holds_up"], x["rule_id"]))
    no_case = sorted({(v["id"], d["rule_id"]) for v in open_ for d in v["blocked_by"]
                      if d["case_id"] is None})
    overdue = [v for v in open_ if v["next_deadline"] and v["next_deadline"]["overdue"]]
    depts: dict[str, dict] = {}
    for v in views.values():
        d = depts.setdefault(v["department"], {
            "department": v["department"], "open": 0, "with_department": 0, "objections": 0,
            "overdue": 0, "awaiting_verification": 0, "missing_documents": 0,
            "official_decisions": defaultdict(int), "days_with_department": [],
            "authorities": set()})
        d["authorities"].add(v["authority_designation"])
        if v["internal_stage"] in wf.OPEN:
            d["open"] += 1
            d["missing_documents"] += len(v["missing_documents"])
        if v["internal_stage"] in wf.WITH_DEPARTMENT:
            d["with_department"] += 1
            d["days_with_department"].append(v["days_in_stage"])
        d["objections"] += v["internal_stage"] == "objection"
        d["awaiting_verification"] += v["internal_stage"] == "decision_recorded"
        d["overdue"] += v in overdue
        if v["official_status"]["status"] in wf.OUTCOMES:
            d["official_decisions"][v["official_status"]["status"]] += 1
    dept_rows = []
    for d in sorted(depts.values(), key=lambda x: (-x["open"], x["department"])):
        w = d.pop("days_with_department")
        dept_rows.append({**d, "official_decisions": dict(d["official_decisions"]),
                          "authorities": sorted(d["authorities"]),
                          "mean_days_with_department": round(sum(w) / len(w), 1) if w
                          else None, "max_days_with_department": max(w) if w else None})
    slim = ("id", "rule_id", "title", "candidate_site_id", "department",
            "authority_designation", "internal_stage", "days_in_stage", "next_deadline",
            "assignee_id")
    return {
        "as_of": as_of.isoformat(),
        "totals": {"cases": len(cases), "open": len(open_),
                   "officially_decided": sum(v["official_status"]["status"] in wf.OUTCOMES
                                             for v in views.values()),
                   "withdrawn": sum(c.stage == "withdrawn" for c in cases),
                   "overdue": len(overdue)},
        "by_internal_stage": {s: {"label": wf.STAGES[s], "count": len(x),
                                  "mean_days": round(sum(x) / len(x), 1),
                                  "max_days": max(x)} for s, x in sorted(by_stage.items())},
        "official_decisions": {o: sum(v["official_status"]["status"] == o
                                      for v in views.values()) for o in wf.OUTCOMES},
        "pending_permissions": [{k: v[k] for k in slim} | {
            "blocked_by": v["blocked_by"], "missing_documents": len(v["missing_documents"]),
            "official_status": v["official_status"]["status"]} for v in open_],
        "missing_documents": [{"case_id": v["id"], "rule_id": v["rule_id"],
                               "department": v["department"], "document_id": m["id"],
                               "name": m["name"]}
                              for v in open_ for m in v["missing_documents"]],
        "bottlenecks": {
            "overdue": [{k: v[k] for k in slim} for v in overdue],
            "longest_in_stage": [{k: v[k] for k in slim} for v in sorted(
                open_, key=lambda v: (-v["days_in_stage"], v["rule_id"]))[:5]],
            "blocking_others": blocking,
            "prerequisites_without_case": [{"case_id": a, "missing_rule": b}
                                           for a, b in no_case],
            "awaiting_decision_verification": [v["id"] for v in open_
                                               if v["internal_stage"] == "decision_recorded"],
            "open_objections": [v["id"] for v in open_ if v["internal_stage"] == "objection"],
            "unassigned": [v["id"] for v in open_ if not v["assignee_id"]],
        },
        "departments": dept_rows,
        "notice": NOTICE,
    }
