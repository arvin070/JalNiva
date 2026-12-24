"""Write docs/openapi.json and docs/API.md from the application's OpenAPI schema.

    cd backend && uv run python ../scripts/export_openapi.py
"""

import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app.main import create_app  # noqa: E402

DOCS = Path(__file__).resolve().parents[1] / "docs"
spec = create_app().openapi()
(DOCS / "openapi.json").write_text(json.dumps(spec, indent=1))
by_tag: dict[str, list] = defaultdict(list)
n_ops = 0
for path, ops in spec["paths"].items():
    for method, op in ops.items():
        if method not in ("get", "post", "put", "patch", "delete"):
            continue
        n_ops += 1
        tag = (op.get("tags") or ["other"])[0]
        summary = (op.get("summary") or "").replace("|", "/")
        desc = (op.get("description") or "").strip().split("\n")[0].replace("|", "/")[:140]
        by_tag[tag].append((path, method.upper(), summary, desc))
lines = ["# JALNIVA API reference", "",
         f"Generated from the OpenAPI schema ({len(spec['paths'])} paths, {n_ops} operations, "
         f"version {spec['info'].get('version')}). Interactive documentation: `/api/v1/docs` on "
         "a running server; machine-readable schema: [openapi.json](openapi.json).", "",
         "All `/api/v1/projects/{project_id}/…` operations need a bearer token and a project "
         "role; each operation checks a specific permission (see `app/core/permissions.py`). "
         "Errors use the envelope `{\"error\": {\"code\", \"message\", \"details\", "
         "\"request_id\"}}`.", ""]
for tag in sorted(by_tag):
    lines += [f"## {tag}", "", "| Method | Path | Summary |", "|---|---|---|"]
    for path, m, s, d in sorted(by_tag[tag]):
        lines.append(f"| {m} | `{path}` | {s}{' — ' + d if d else ''} |")
    lines.append("")
(DOCS / "API.md").write_text("\n".join(lines))
print(f"{len(spec['paths'])} paths, {n_ops} operations, {len(by_tag)} tags")
