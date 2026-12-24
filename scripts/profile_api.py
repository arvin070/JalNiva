"""Measure API latency against a running JALNIVA stack (M36 performance profiling).

    JALNIVA_DEMO_PASSWORD=... cd backend && uv run python ../scripts/profile_api.py \
        [--api http://localhost:8001] [--n 10] [--out ../reports/performance.json]

Signs in as the demo administrator, finds the KK-DEMO project and times read endpoints
used by the dashboards and the assistant. Reports p50 / p95 / max in milliseconds.
"""

import argparse
import json
import os
import statistics
import sys
import time

import httpx


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://localhost:8001")
    ap.add_argument("--n", type=int, default=10)
    ap.add_argument("--out")
    a = ap.parse_args()
    pw = os.environ.get("JALNIVA_DEMO_PASSWORD")
    if not pw:
        print("Set JALNIVA_DEMO_PASSWORD", file=sys.stderr)
        return 2
    c = httpx.Client(base_url=f"{a.api}/api/v1", timeout=120)
    tok = c.post("/auth/login", json={"email": "demo.admin@jalniva-demo.example.com",
                                      "password": pw}).json()["access_token"]
    c.headers["Authorization"] = f"Bearer {tok}"
    pid = next(p["id"] for p in c.get("/projects").json() if p["code"] == "KK-DEMO")
    b = f"/projects/{pid}"
    dam = next(f["id"] for f in c.get(f"{b}/layers/candidate-sites?limit=5000").json()["features"]
               if f["properties"]["candidate_code"] == "CD-0001")
    dpr = c.get(f"{b}/dpr").json()[0]["id"]
    reads = {
        "project list": "/projects", "layer list": f"{b}/layers",
        "candidate layer (all)": f"{b}/layers/candidate-sites?limit=5000",
        "watersheds": f"{b}/watersheds", "latest MCDA": f"{b}/analysis-results/latest?kind=mcda",
        "permit dashboard": f"{b}/permit-dashboard", "documents": f"{b}/documents",
        "cost estimates": f"{b}/cost-estimates", "portfolio runs": f"{b}/portfolio/runs",
        "3D model (GLB)": f"{b}/viz/candidates/{dam}/model.glb",
        "DPR export (PDF)": f"{b}/dpr/{dpr}/export.pdf",
    }
    posts = {"assistant: compare sites": (f"{b}/assistant/ask",
                                          {"query": "Compare these three sites."}),
             "assistant: budget plan": (f"{b}/assistant/ask",
                                        {"query": "Suggest a plan within Rs. 50 lakhs."})}
    out = {}
    for name, path in reads.items():
        ts = []
        for _ in range(a.n):
            t0 = time.perf_counter()
            r = c.get(path)
            ts.append((time.perf_counter() - t0) * 1000)
            r.raise_for_status()
        out[name] = ts
    for name, (path, body) in posts.items():
        ts = []
        for _ in range(max(3, a.n // 3)):
            t0 = time.perf_counter()
            c.post(path, json=body).raise_for_status()
            ts.append((time.perf_counter() - t0) * 1000)
        out[name] = ts
    rows = {k: {"n": len(v), "p50_ms": round(statistics.median(v), 1),
                "p95_ms": round(sorted(v)[max(0, int(len(v) * 0.95) - 1)], 1),
                "max_ms": round(max(v), 1)} for k, v in out.items()}
    for k, v in rows.items():
        print(f"{k:28s} p50 {v['p50_ms']:8.1f} ms  p95 {v['p95_ms']:8.1f} ms  (n={v['n']})")
    if a.out:
        with open(a.out, "w") as fh:
            json.dump(rows, fh, indent=2)
    return 0


if __name__ == "__main__":
    sys.exit(main())
