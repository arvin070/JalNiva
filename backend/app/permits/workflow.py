"""M31 workflow definition: stages, transitions and the event hash chain.

Pure functions, no database. The service layer applies them under a row lock.
"""

import hashlib
import json
from typing import Any

from app.core.permissions import Permission

P = Permission

STAGES = {
    "preparing": "Preparing documents (internal)",
    "internal_review": "Internal review (internal)",
    "returned": "Returned by internal reviewer (internal)",
    "ready_to_submit": "Cleared internally for submission (internal)",
    "submitted": "Submission recorded; awaiting department",
    "under_verification": "Department verification recorded as in progress",
    "objection": "Objection recorded; response pending",
    "decision_recorded": "Decision recorded; awaiting officer verification of evidence",
    "decision_verified": "Decision verified by an officer against attached evidence",
    "withdrawn": "Withdrawn",
}
OPEN = set(STAGES) - {"decision_verified", "withdrawn"}
WITH_DEPARTMENT = {"submitted", "under_verification"}
OUTCOMES = ("granted", "granted_with_conditions", "rejected", "not_required")
SATISFIED = {"granted", "granted_with_conditions", "not_required"}
# M18 verification status written when an officer verifies a recorded decision
TO_M18 = {"granted": "verified_obtained", "granted_with_conditions": "verified_obtained",
          "not_required": "verified_not_required", "rejected": "rejected"}
EVIDENCE_PURPOSES = ("required_document", "acknowledgement", "department_note",
                     "objection_letter", "response", "decision_order", "other")
# Folder (M29) a newly uploaded evidence file is filed in
PURPOSE_FOLDER = {"required_document": "09", "acknowledgement": "09",
                  "department_note": "10", "objection_letter": "10", "response": "10",
                  "decision_order": "12", "other": "09"}

# action: (allowed from-stages, to-stage or None for "no stage change", permission)
TRANSITIONS: dict[str, tuple[set[str], str | None, Permission]] = {
    "submit_for_review": ({"preparing", "returned"}, "internal_review", P.PERMIT_MANAGE),
    "approve_internal": ({"internal_review"}, "ready_to_submit", P.PERMIT_REVIEW),
    "return_internal": ({"internal_review"}, "returned", P.PERMIT_REVIEW),
    "record_submission": ({"ready_to_submit"}, "submitted", P.PERMIT_MANAGE),
    "record_department_verification": ({"submitted"}, "under_verification",
                                       P.PERMIT_MANAGE),
    "record_objection": ({"submitted", "under_verification"}, "objection", P.PERMIT_MANAGE),
    "revise_documents": ({"objection"}, "preparing", P.PERMIT_MANAGE),
    "record_resubmission": ({"objection"}, "submitted", P.PERMIT_MANAGE),
    "record_decision": ({"submitted", "under_verification", "objection"},
                        "decision_recorded", P.PERMIT_MANAGE),
    "verify_decision": ({"decision_recorded"}, "decision_verified", P.COMPLIANCE_VERIFY),
    "reject_decision_record": ({"decision_recorded"}, None, P.COMPLIANCE_VERIFY),
    "reopen": ({"decision_verified"}, "submitted", P.COMPLIANCE_VERIFY),
    "withdraw": (OPEN, "withdrawn", P.PERMIT_MANAGE),
    # bookkeeping: no stage change
    "assign": (set(STAGES) - {"withdrawn"}, None, P.PERMIT_MANAGE),
    "set_deadlines": (OPEN, None, P.PERMIT_MANAGE),
    "set_dependencies": (OPEN, None, P.PERMIT_MANAGE),
    "link_evidence": (set(STAGES) - {"withdrawn"}, None, P.PERMIT_MANAGE),
    "remark": (set(STAGES), None, P.PROJECT_READ),
}
STAGE_ACTIONS = {a for a, (_, to, _) in TRANSITIONS.items() if to is not None} | {
    "reject_decision_record"}


def check(action: str, stage: str) -> tuple[str | None, Permission]:
    """(to-stage, permission) or ValueError naming what is allowed."""
    if action not in TRANSITIONS:
        raise ValueError(f"Unknown action '{action}'")
    allowed, to, perm = TRANSITIONS[action]
    if stage not in allowed:
        ok = sorted(a for a, (frm, _, _) in TRANSITIONS.items() if stage in frm)
        raise ValueError(f"'{action}' is not possible at stage '{stage}'; possible: {ok}")
    return to, perm


def canonical(event: dict[str, Any]) -> str:
    return json.dumps(event, sort_keys=True, separators=(",", ":"), default=str)


def chain_hash(prev_hash: str, event: dict[str, Any]) -> str:
    return hashlib.sha256((prev_hash + canonical(event)).encode()).hexdigest()


def event_body(case_id, seq, action, from_stage, to_stage, actor_id, occurred_at,
               payload) -> dict[str, Any]:
    return {"case_id": str(case_id), "seq": seq, "action": action, "from": from_stage,
            "to": to_stage, "actor": str(actor_id) if actor_id else None,
            "at": occurred_at.isoformat(), "payload": payload}


def verify_chain(events: list[dict[str, Any]]) -> dict[str, Any]:
    """events: dicts with the stored fields, in seq order."""
    prev = "0" * 64
    for i, e in enumerate(events, start=1):
        body = event_body(e["case_id"], e["seq"], e["action"], e["from_stage"],
                          e["to_stage"], e["actor_id"], e["occurred_at"], e["payload"])
        if e["seq"] != i:
            return {"intact": False, "broken_at_seq": e["seq"], "reason": "sequence gap"}
        if e["prev_hash"] != prev:
            return {"intact": False, "broken_at_seq": e["seq"], "reason": "prev_hash mismatch"}
        if chain_hash(prev, body) != e["hash"]:
            return {"intact": False, "broken_at_seq": e["seq"], "reason": "content altered"}
        prev = e["hash"]
    return {"intact": True, "events": len(events), "head": prev}
