"""Frozen, checksummed snapshots of a project's layers, and diffs between them."""

import hashlib
import json
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.geo.geometry import to_geojson
from app.models.geo import ProjectVersion
from app.models.project import Project
from app.services.layers import LAYERS, to_feature

# Timestamps change on no-op saves; they are kept in the snapshot but not in feature hashes.
_VOLATILE = {"created_at", "updated_at"}


def canonical(data: Any) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), default=str).encode()


def feature_hash(feature: dict) -> str:
    props = {k: v for k, v in feature["properties"].items() if k not in _VOLATILE}
    return hashlib.sha256(canonical({"g": feature["geometry"], "p": props})).hexdigest()


def build_snapshot(db: Session, project: Project) -> dict[str, Any]:
    layers: dict[str, Any] = {}
    hashes: dict[str, dict[str, str]] = {}
    for name, spec in LAYERS.items():
        rows = db.scalars(select(spec.model).where(spec.model.project_id == project.id)
                          .order_by(spec.model.id))
        features = [to_feature(spec, r) for r in rows]
        layers[name] = {"type": "FeatureCollection", "features": features}
        hashes[name] = {f["id"]: feature_hash(f) for f in features}
    return {
        "project": {
            "id": str(project.id), "code": project.code, "name": project.name,
            "status": project.status, "metric_crs_epsg": project.metric_crs_epsg,
            "study_area": to_geojson(project.study_area),
        },
        "crs": "EPSG:4326",
        "layers": layers,
        "feature_hashes": hashes,
        "counts": {k: len(v["features"]) for k, v in layers.items()},
    }


def create_version(db: Session, project: Project, *, label: str, notes: str | None,
                   user_id) -> ProjectVersion:
    # Lock the project row so concurrent snapshots get distinct version numbers.
    db.execute(select(Project.id).where(Project.id == project.id).with_for_update())
    number = (db.scalar(select(func.max(ProjectVersion.version))
                        .where(ProjectVersion.project_id == project.id)) or 0) + 1
    snapshot = build_snapshot(db, project)
    version = ProjectVersion(
        project_id=project.id, version=number, label=label, notes=notes, snapshot=snapshot,
        checksum_sha256=hashlib.sha256(canonical(snapshot)).hexdigest(), created_by_id=user_id,
    )
    db.add(version)
    db.flush()
    return version


def diff(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for layer in sorted(set(old["feature_hashes"]) | set(new["feature_hashes"])):
        a, b = old["feature_hashes"].get(layer, {}), new["feature_hashes"].get(layer, {})
        out[layer] = {
            "added": sorted(set(b) - set(a)),
            "removed": sorted(set(a) - set(b)),
            "changed": sorted(k for k in set(a) & set(b) if a[k] != b[k]),
            "unchanged": len([k for k in set(a) & set(b) if a[k] == b[k]]),
        }
    return out
