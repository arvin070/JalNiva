"""M35 field verification: validation, synchronisation with conflict handling, photos,
officer decisions and recalculation of affected planning results.

Sync rules (per submission, by section):
- a new submission (base_revision 0) is created;
- base_revision == current revision: the changed sections are applied;
- otherwise, if none of the changed sections changed on the server since base_revision,
  they are merged; if any did, the operation is a conflict and the server copy is returned
  so the device can resolve it (resend on the new revision, or discard);
- a submission an officer has decided on is locked.
Repeated operation ids return the stored outcome (idempotent retries after bad networks).
"""

import mimetypes
import uuid
from datetime import UTC, datetime
from typing import Any, BinaryIO

from geoalchemy2.shape import from_shape
from shapely.geometry import Point
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import ForbiddenError, ValidationAppError
from app.core.permissions import Permission, has_permission
from app.documents import extract as ex
from app.ingest.storage import ObjectStore
from app.models.auth import Role, User
from app.models.field import (
    SECTIONS,
    FieldAssignment,
    FieldPhoto,
    FieldSubmission,
    FieldSyncOp,
    SiteDecision,
)
from app.models.geo import CandidateSite, Survey
from app.models.hydro import AnalysisResult
from app.processing.jobs import params_hash, software_versions
from app.services import rulesets

SOIL_KEYS = {"texture", "hsg", "colour", "moisture", "infiltration_observation",
             "depth_to_hard_strata_m", "notes"}
STREAM_KEYS = {"flow_status", "flow_marks_m", "channel_width_m", "bank_height_m", "sediment",
               "erosion", "notes"}
LAND_KEYS = {"ownership_observed", "encroachment", "access", "notes"}
FLOW = ("perennial", "seasonal", "ephemeral", "dry", "unknown")
HSG = ("A", "B", "C", "D")
SEVERITY = ("low", "medium", "high")
OWNERSHIP = ("government", "private", "community", "mixed", "unknown")
DECISIONS = {"accept": "field_accepted", "reject": "field_rejected",
             "request_reassessment": "field_reassessment"}
# Field values that feed site parameters once an officer accepts the visit
PARAM_MAP = {("soil", "hsg"): "soil_hsg", ("measurements", "terrain_slope_pct"):
             "terrain_slope_pct", ("measurements", "gw_depth_m"): "gw_depth_m",
             ("measurements", "channel_slope_pct"): "channel_slope_pct",
             ("land_remarks", "ownership_observed"): "land_status"}
STALE_KINDS = ("mcda", "site_ranking", "water_storage", "environmental_screening",
               "land_analysis", "hazard_screening", "portfolio_optimization",
               "permission_checklist")


def now() -> datetime:
    return datetime.now(UTC)


def _num(v, name, lo=None, hi=None) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ValidationAppError(f"{name} must be a number")
    if (lo is not None and v < lo) or (hi is not None and v > hi):
        raise ValidationAppError(f"{name} out of range")
    return float(v)


def validate(data: dict[str, Any], role: Role | None) -> dict[str, Any]:
    unknown = sorted(set(data) - set(SECTIONS))
    if unknown:
        raise ValidationAppError(f"Unknown sections {unknown}", details={"sections": SECTIONS})
    out: dict[str, Any] = {}
    for sec, v in data.items():
        if sec == "gps":
            out[sec] = {"lat": _num(v.get("lat"), "gps.lat", -90, 90),
                        "lon": _num(v.get("lon"), "gps.lon", -180, 180),
                        "accuracy_m": _num(v.get("accuracy_m"), "gps.accuracy_m", 0, 10000),
                        "captured_at": str(v.get("captured_at") or ""),
                        "source": v.get("source") if v.get("source") in ("device", "manual")
                        else "device"}
            if not out[sec]["captured_at"]:
                raise ValidationAppError("gps.captured_at is required")
        elif sec == "measurements":
            if not isinstance(v, dict):
                raise ValidationAppError("measurements must be an object")
            out[sec] = {}
            for k, m in v.items():
                if not isinstance(m, dict) or not m.get("unit"):
                    raise ValidationAppError(f"measurements.{k} needs value and unit")
                out[sec][k] = {"value": _num(m.get("value"), f"measurements.{k}"),
                               "unit": str(m["unit"])[:20], "method": str(m.get("method", ""))[:80]}
        elif sec in ("soil", "stream", "land_remarks"):
            allowed = {"soil": SOIL_KEYS, "stream": STREAM_KEYS, "land_remarks": LAND_KEYS}[sec]
            bad = sorted(set(v) - allowed)
            if bad:
                raise ValidationAppError(f"{sec}: unknown fields {bad}")
            if sec == "soil" and v.get("hsg") not in (None, *HSG):
                raise ValidationAppError(f"soil.hsg must be one of {HSG}")
            if sec == "stream" and v.get("flow_status") not in (None, *FLOW):
                raise ValidationAppError(f"stream.flow_status must be one of {FLOW}")
            if sec == "land_remarks" and v.get("ownership_observed") not in (None, *OWNERSHIP):
                raise ValidationAppError(f"ownership_observed must be one of {OWNERSHIP}")
            out[sec] = v
        elif sec == "community_feedback":
            if not isinstance(v, list):
                raise ValidationAppError("community_feedback must be a list")
            out[sec] = [{"group": str(x.get("group", ""))[:120], "summary":
                         str(x.get("summary", ""))[:2000],
                         "consent_noted": bool(x.get("consent_noted"))} for x in v]
        elif sec == "hazards":
            if not isinstance(v, list) or any(x.get("severity") not in SEVERITY for x in v):
                raise ValidationAppError(f"hazards: each needs severity in {SEVERITY}")
            out[sec] = [{"type": str(x.get("type", ""))[:60], "severity": x["severity"],
                         "notes": str(x.get("notes", ""))[:1000]} for x in v]
        elif sec == "recommendation":
            if not has_permission(role, Permission.STRUCTURE_WRITE):
                raise ForbiddenError("Only engineers record engineering recommendations")
            out[sec] = {"structure_type": v.get("structure_type"),
                        "remarks": str(v.get("remarks", ""))[:4000]}
        elif sec == "notes":
            out[sec] = str(v)[:4000]
    return out


def _survey(db: Session, s: FieldSubmission, user: User) -> None:
    """Keep the survey layer (M03) in step so maps and the M33 dashboard show the visit."""
    if s.latitude is None:
        return
    obs = {k: v for k, v in s.data.items() if k != "gps"}
    sv = db.get(Survey, s.survey_id) if s.survey_id else None
    if sv is None:
        sv = Survey(project_id=s.project_id, candidate_site_id=s.candidate_site_id,
                    origin="survey", created_by_id=user.id, status="submitted")
        db.add(sv)
    sv.geom = from_shape(Point(s.longitude, s.latitude), srid=4326)
    sv.gps_accuracy_m, sv.surveyed_at = s.gps_accuracy_m, s.captured_at
    sv.observations = {"field_submission_id": str(s.id), "revision": s.revision, **obs}
    sv.notes = f"Field submission {s.id} (rev {s.revision})"
    db.flush()
    s.survey_id = sv.id


def apply_op(db: Session, project, user: User, role: Role | None, op: dict[str, Any]
             ) -> dict[str, Any]:
    op_id = uuid.UUID(str(op["op_id"]))
    done = db.get(FieldSyncOp, op_id)
    if done is not None:
        return {**done.outcome, "result": "duplicate"}
    try:
        out = _apply(db, project, user, role, op)
    except (ValidationAppError, ForbiddenError) as exc:
        out = {"op_id": str(op_id), "submission_id": str(op.get("submission_id")),
               "result": "rejected", "error": exc.message}
    db.add(FieldSyncOp(op_id=op_id, user_id=user.id, outcome=out))
    db.flush()
    return out


def _apply(db, project, user, role, op) -> dict[str, Any]:
    if not has_permission(role, Permission.SURVEY_SUBMIT):
        raise ForbiddenError("Your project role cannot submit field data")
    sid = uuid.UUID(str(op["submission_id"]))
    changed = list(op.get("changed_sections") or op.get("data", {}).keys())
    data = validate({k: v for k, v in (op.get("data") or {}).items() if k in changed}, role)
    s = db.get(FieldSubmission, sid)
    base = int(op.get("base_revision", 0))
    res = {"op_id": str(op["op_id"]), "submission_id": str(sid)}
    if s is None:
        if base != 0:
            raise ValidationAppError("Unknown submission for an update")
        c = db.get(CandidateSite, uuid.UUID(str(op["candidate_site_id"])))
        if c is None or c.project_id != project.id:
            raise ValidationAppError("Candidate site not in this project")
        asg = None
        if op.get("assignment_id"):
            asg = db.get(FieldAssignment, uuid.UUID(str(op["assignment_id"])))
            if asg is None or asg.project_id != project.id or asg.candidate_site_id != c.id:
                raise ValidationAppError("Assignment does not match the site")
            if asg.assignee_id != user.id:
                raise ForbiddenError("This visit is assigned to someone else")
            asg.status, asg.updated_at = "submitted", now()
        if "gps" not in data:
            raise ValidationAppError("A new submission needs a GPS position (gps section)")
        s = FieldSubmission(id=sid, project_id=project.id, candidate_site_id=c.id,
                            assignment_id=asg.id if asg else None, surveyor_id=user.id,
                            device_id=str(op.get("device_id") or "")[:80] or None,
                            captured_at=datetime.fromisoformat(
                                str(op.get("captured_at") or data["gps"]["captured_at"])
                                .replace("Z", "+00:00")),
                            data=data, revision=1,
                            revisions=[{"rev": 1, "sections": sorted(data), "by": str(user.id),
                                        "at": now().isoformat()}], status="submitted")
        db.add(s)
        res["result"] = "created"
    else:
        if s.project_id != project.id:
            raise ValidationAppError("Submission not in this project")
        if s.surveyor_id != user.id and not has_permission(role, Permission.SURVEY_VERIFY):
            raise ForbiddenError("Only the surveyor who recorded it (or a verifier) can edit "
                                 "this submission")
        if s.status in ("accepted", "rejected"):
            raise ValidationAppError(f"Submission is locked after an officer decision "
                                     f"({s.status}); request a reassessment")
        since = {sec for r in s.revisions if r["rev"] > base for sec in r["sections"]}
        clash = sorted(since & set(data))
        if clash:
            return {**res, "result": "conflict", "conflicting_sections": clash,
                    "server_revision": s.revision, "server_data": s.data}
        res["result"] = "updated" if base == s.revision else "merged"
        s.data = {**s.data, **data}
        s.revision += 1
        s.revisions = [*s.revisions, {"rev": s.revision, "sections": sorted(data),
                                      "by": str(user.id), "at": now().isoformat()}]
        s.updated_at = now()
    g = s.data.get("gps")
    if g:
        s.latitude, s.longitude, s.gps_accuracy_m = g["lat"], g["lon"], g["accuracy_m"]
    db.flush()
    _survey(db, s, user)
    return {**res, "revision": s.revision}


def store_photo(db: Session, store: ObjectStore, s: FieldSubmission, photo_id: uuid.UUID,
                stream: BinaryIO, file_name: str, max_bytes: int, user: User,
                meta: dict[str, Any]) -> tuple[FieldPhoto, bool]:
    old = db.get(FieldPhoto, photo_id)
    if old is not None:
        if old.submission_id != s.id:
            raise ValidationAppError("Photo id already used for another submission")
        return old, False
    mt = mimetypes.guess_type(file_name)[0] or ""
    if not mt.startswith("image/"):
        raise ValidationAppError("Photos must be image files")
    obj = store.put_stream(stream, file_name, max_bytes)
    exif = ex.extract(obj.path, file_name, want_ocr=False).get("metadata", {})
    p = FieldPhoto(id=photo_id, submission_id=s.id, storage_uri=store.uri(obj),
                   sha256=obj.sha256, size_bytes=obj.size_bytes, media_type=mt,
                   caption=(meta.get("caption") or None),
                   taken_at=meta.get("taken_at"), latitude=meta.get("lat"),
                   longitude=meta.get("lon"), gps_accuracy_m=meta.get("accuracy_m"),
                   exif=exif, uploaded_by_id=user.id)
    db.add(p)
    return p, True


def photo_view(p: FieldPhoto) -> dict:
    gps = (p.exif or {}).get("gps")
    return {"id": str(p.id), "sha256": p.sha256, "size_bytes": p.size_bytes,
            "caption": p.caption, "taken_at": p.taken_at.isoformat() if p.taken_at else None,
            "device_position": {"lat": p.latitude, "lon": p.longitude,
                                "accuracy_m": p.gps_accuracy_m} if p.latitude is not None
            else None, "exif_position": gps,
            "geotag": "device and EXIF" if gps and p.latitude is not None else
            "device" if p.latitude is not None else "EXIF" if gps else "none"}


def field_params(db: Session, c: CandidateSite) -> tuple[dict, dict]:
    """Site parameters from the newest officer-accepted field submission."""
    s = db.scalar(select(FieldSubmission).where(FieldSubmission.candidate_site_id == c.id,
                                                FieldSubmission.status == "accepted")
                  .order_by(FieldSubmission.updated_at.desc()).limit(1))
    if s is None:
        return {}, {}
    p, src = {}, {}
    for (sec, key), param in PARAM_MAP.items():
        v = (s.data.get(sec) or {}).get(key)
        if isinstance(v, dict):
            v = v.get("value")
        if v is None or v == "unknown":
            continue
        p[param], src[param] = v, f"field survey {s.id} rev {s.revision} (accepted by officer)"
    return p, src


def recalculate(db: Session, project, c: CandidateSite, user: User, reason: str
                ) -> dict[str, Any]:
    """Re-run the cheap, deterministic site evaluations (M12, M19) for this site and list
    stored results that cover it and should be re-run from their own screens."""
    from app.feasibility import engine as fe
    from app.rules import engine as re_
    from app.services.site_params import candidate_params
    out: dict[str, Any] = {"rerun": [], "needs_rerun": []}
    rules, meta = rulesets.resolve(db, "structure_recommendation", None)
    params, sources = candidate_params(db, c)
    objectives = {"recharge": 1.0, "storage": 1.0}
    ev = re_.evaluate(rules, params, objectives)
    rec = {"banner": re_.BANNER, "rule_set": meta, "objectives": objectives,
           "candidates": {str(c.id): {"candidate_code": c.candidate_code,
                                      "generated_as": c.structure_type, "parameters": params,
                                      "parameter_sources": sources, **ev}},
           "warnings": [f"Recalculated after field decision: {reason}"]}
    for kind, result, ph in (("structure_recommendation", rec, "rec"),):
        p = {"trigger": "field_decision", "candidate_ids": [str(c.id)], "reason": reason}
        row = AnalysisResult(project_id=project.id, kind=kind, params=p,
                             params_hash=params_hash(ph, p, []),
                             inputs=[{"candidate_id": str(c.id)}], result=result,
                             software=software_versions(), created_by_id=user.id)
        db.add(row)
        db.flush()
        out["rerun"].append({"kind": kind, "result_id": str(row.id)})
    frules, fmeta = rulesets.resolve(db, "feasibility_decision", None)
    d = fe.evaluate(db, c, frules)
    fres = {"rule_set": fmeta, "candidates": {str(c.id): d},
            "status_counts": {d["status"]: 1}, "notice": fe.NOTICE,
            "warnings": [f"Recalculated after field decision: {reason}"]}
    p = {"trigger": "field_decision", "candidate_ids": [str(c.id)], "reason": reason}
    row = AnalysisResult(project_id=project.id, kind="feasibility_decision", params=p,
                         params_hash=params_hash("feasibility", p, []),
                         inputs=[{"candidate_id": str(c.id)}], result=fres,
                         software=software_versions(), created_by_id=user.id)
    db.add(row)
    db.flush()
    out["rerun"].append({"kind": "feasibility_decision", "result_id": str(row.id),
                         "status": d["status"]})
    for r in db.scalars(select(AnalysisResult).where(AnalysisResult.project_id == project.id,
                                                     AnalysisResult.kind.in_(STALE_KINDS))
                        .order_by(AnalysisResult.created_at.desc())):
        covers = str(c.id) in (r.result.get("candidates") or {}) or any(
            str(c.id) == (i or {}).get("candidate_id") for i in (r.inputs or []))
        if covers and r.kind not in {x["kind"] for x in out["needs_rerun"]}:
            out["needs_rerun"].append({"kind": r.kind, "result_id": str(r.id),
                                       "why": "covers this site; re-run it from its module to "
                                              "use the field data"})
    out["field_parameters"] = field_params(db, c)[0]
    return out


def decide(db: Session, project, c: CandidateSite, decision: str, reasons: str,
           designation: str, user: User) -> SiteDecision:
    if decision not in DECISIONS:
        raise ValidationAppError(f"decision must be one of {list(DECISIONS)}")
    subs = list(db.scalars(select(FieldSubmission).where(
        FieldSubmission.candidate_site_id == c.id,
        FieldSubmission.status.in_(("submitted", "reassessment_requested")))))
    if decision == "accept" and not subs:
        raise ValidationAppError("No field submission awaits a decision for this site")
    if any(s.surveyor_id == user.id for s in subs):
        raise ForbiddenError("An officer cannot decide on their own field submission")
    st = {"accept": "accepted", "reject": "rejected",
          "request_reassessment": "reassessment_requested"}[decision]
    for s in subs:
        s.status, s.updated_at = st, now()
    c.status = DECISIONS[decision]
    d = SiteDecision(project_id=project.id, candidate_site_id=c.id,
                     submission_ids=[str(s.id) for s in subs], decision=decision,
                     reasons=reasons, officer_designation=designation, decided_by_id=user.id)
    db.add(d)
    db.flush()
    for s in subs:
        if s.survey_id:
            sv = db.get(Survey, s.survey_id)
            if sv and decision == "accept":
                sv.status, sv.verified_by_id = "verified", user.id
    if decision == "accept":
        d.recalculation = recalculate(db, project, c, user, f"site accepted ({d.id})")
    elif decision == "request_reassessment":
        for a in db.scalars(select(FieldAssignment).where(
                FieldAssignment.candidate_site_id == c.id,
                FieldAssignment.status.in_(("submitted", "closed")))):
            a.status = "assigned"
    return d


def sub_view(s: FieldSubmission, photos: list[FieldPhoto] | None = None) -> dict:
    return {"id": str(s.id), "candidate_site_id": str(s.candidate_site_id),
            "assignment_id": str(s.assignment_id) if s.assignment_id else None,
            "surveyor_id": str(s.surveyor_id), "device_id": s.device_id,
            "captured_at": s.captured_at.isoformat(), "latitude": s.latitude,
            "longitude": s.longitude, "gps_accuracy_m": s.gps_accuracy_m, "data": s.data,
            "revision": s.revision, "revisions": s.revisions, "status": s.status,
            "survey_id": str(s.survey_id) if s.survey_id else None,
            "photos": [photo_view(p) for p in photos or []]}

