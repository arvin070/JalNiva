/** M35 offline field verification app (installable PWA, mobile layout).
 * Works without a connection: visits, drafts, queued operations and photos live in
 * IndexedDB. Sync requires a connection and a signed-in session. */
import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import { API_BASE } from "../api/client";
import { useAuth } from "../auth/AuthContext";
import { session } from "../auth/session";
import { idb } from "../field/store";
import { applyResult, type Draft, editDraft, locate, makeOp, type Op, type OpResult, type PhotoRec,
  resolveConflict, type Section, uuid } from "../field/sync";

/* eslint-disable @typescript-eslint/no-explicit-any */
interface Visit { id: string; projectId: string; candidate_site_id: string; candidate_code: string; structure_type: string;
  latitude: number; longitude: number; due_on: string | null; instructions: string | null; status: string; demonstration_site: boolean }
interface Identity { id: "identity"; userId: string; name: string; canRecommend: boolean; deviceId: string; projects: { id: string; code: string; name: string }[] }

const box = "w-full rounded-md border border-slate-300 px-2 py-2 text-base";
const sel = (v: string, opts: string[], on: (v: string) => void, label: string) => (
  <label className="block text-sm"><span className="font-medium">{label}</span>
    <select className={box} value={v} onChange={(e) => on(e.target.value)}><option value="">—</option>{opts.map((o) => <option key={o}>{o}</option>)}</select></label>);

export function FieldAppPage() {
  const { me, membership } = useAuth();
  const [online, setOnline] = useState(navigator.onLine);
  const [ident, setIdent] = useState<Identity | null>(null);
  const [visits, setVisits] = useState<Visit[]>([]);
  const [drafts, setDrafts] = useState<Draft[]>([]);
  const [outbox, setOutbox] = useState<Op[]>([]);
  const [photos, setPhotos] = useState<PhotoRec[]>([]);
  const [open, setOpenState] = useState<Draft | null>(null);
  // Latest draft, updated synchronously so rapid edits never start from a stale copy.
  const latest = useRef<Draft | null>(null);
  const setOpen = (d: Draft | null) => { latest.current = d; setOpenState(d); };
  const [msg, setMsg] = useState<string>("");
  const [busy, setBusy] = useState(false);

  const refresh = useCallback(async () => {
    setIdent((await idb.get<Identity>("meta", "identity")) ?? null);
    setVisits(await idb.all<Visit>("assignments"));
    setDrafts(await idb.all<Draft>("drafts"));
    setOutbox(await idb.all<Op>("outbox"));
    setPhotos(await idb.all<PhotoRec>("photos"));
  }, []);
  useEffect(() => {
    refresh();
    const on = () => setOnline(true), off = () => setOnline(false);
    window.addEventListener("online", on); window.addEventListener("offline", off);
    return () => { window.removeEventListener("online", on); window.removeEventListener("offline", off); };
  }, [refresh]);

  const download = async () => {
    if (!me) { setMsg("Sign in (online) to download visits."); return; }
    setBusy(true); setMsg("");
    try {
      const projects = await session.request<{ id: string; code: string; name: string }[]>("/projects");
      const prev = await idb.get<Identity>("meta", "identity");
      const id: Identity = { id: "identity", userId: me.id, name: me.full_name,
        canRecommend: !!membership?.permissions.includes("structure:write"),
        deviceId: prev?.userId === me.id ? prev.deviceId : `web-${uuid().slice(0, 8)}`,
        projects: projects.map((p) => ({ id: p.id, code: p.code, name: p.name })) };
      if (prev && prev.userId !== me.id && (await idb.all("outbox")).length) {
        setMsg("Another user's unsynced data is on this device; sync it before switching users."); return;
      }
      await idb.put("meta", id);
      await idb.clear("assignments");
      let n = 0;
      for (const p of projects) {
        const r = await session.request<{ assignments: Omit<Visit, "projectId">[] }>(`/projects/${p.id}/field/assignments?mine=true`);
        for (const a of r.assignments) { await idb.put("assignments", { ...a, projectId: p.id }); n++; }
      }
      setMsg(`${n} visit(s) downloaded for offline use.`);
      await refresh();
    } catch (e: any) { setMsg(`Download failed: ${e.message ?? e}`); } finally { setBusy(false); }
  };

  const startVisit = async (v: Visit) => {
    const existing = drafts.find((d) => d.assignmentId === v.id && d.status !== "synced") ?? drafts.find((d) => d.assignmentId === v.id);
    if (existing) { setOpen(existing); return; }
    if (!ident) return;
    const d: Draft = { id: uuid(), projectId: v.projectId, candidateSiteId: v.candidate_site_id, candidateCode: v.candidate_code,
      assignmentId: v.id, surveyorId: ident.userId, capturedAt: new Date().toISOString(), data: {}, serverRevision: 0,
      dirty: [], status: "draft", updatedAt: new Date().toISOString() };
    await idb.put("drafts", d); setOpen(d); refresh();
  };
  const save = async (d: Draft) => { setOpen(d); await idb.put("drafts", d); refresh(); };
  const set = (section: Section, value: unknown) => {
    const cur = latest.current;
    if (cur) void save(editDraft(cur, section, value));
  };
  const queue = async () => {
    const cur = latest.current;
    if (!cur) return;
    if (!cur.data.gps) { setMsg("Capture a GPS position before queueing."); return; }
    const op = makeOp(cur);
    await idb.put("outbox", op);
    await save({ ...cur, status: "queued" });
    setMsg("Queued. It will be sent at the next sync.");
  };

  const sync = async () => {
    if (!online) { setMsg("Offline: data stays on this device until you are online."); return; }
    if (!me) { setMsg("Sign in to sync."); return; }
    if (ident && me.id !== ident.userId) { setMsg("Signed-in user differs from the surveyor recorded on this device."); return; }
    setBusy(true); setMsg("");
    try {
      const ops = await idb.all<Op>("outbox");
      const byProject = new Map<string, Op[]>();
      for (const o of ops) byProject.set(o.projectId, [...(byProject.get(o.projectId) ?? []), o]);
      const counts: Record<string, number> = {};
      for (const [pid, list] of byProject) {
        const r = await session.request<{ results: OpResult[] }>(`/projects/${pid}/field/sync`, { method: "POST",
          body: { device_id: ident?.deviceId ?? "web", operations: list.map(({ seq: _s, projectId: _p, ...o }) => o) } });
        for (const [i, res] of r.results.entries()) {
          const op = list[i];
          counts[res.result] = (counts[res.result] ?? 0) + 1;
          const d = await idb.get<Draft>("drafts", op.submission_id);
          if (d) await idb.put("drafts", applyResult(d, res, op));
          await idb.del("outbox", op.seq!);
        }
      }
      let up = 0;
      for (const p of await idb.all<PhotoRec>("photos")) {
        const d = await idb.get<Draft>("drafts", p.submissionId);
        if (p.uploaded || !d || d.serverRevision === 0) continue;
        const f = new FormData();
        f.append("photo_id", p.id); f.append("file", p.blob, p.name); f.append("taken_at", p.takenAt);
        if (p.lat != null) { f.append("lat", String(p.lat)); f.append("lon", String(p.lon)); f.append("accuracy_m", String(p.accuracy)); }
        if (p.caption) f.append("caption", p.caption);
        const res = await fetch(`${API_BASE}/projects/${p.projectId}/field/submissions/${p.submissionId}/photos`, {
          method: "POST", body: f, headers: { Authorization: `Bearer ${session.accessToken}` } });
        await idb.put("photos", { ...p, uploaded: res.ok, error: res.ok ? undefined : `HTTP ${res.status}` });
        if (res.ok) up++;
      }
      setMsg(`Sync done: ${Object.entries(counts).map(([k, v]) => `${v} ${k}`).join(", ") || "nothing queued"}; ${up} photo(s) uploaded.`);
      await refresh();
      if (open) setOpen((await idb.get<Draft>("drafts", open.id)) ?? null);
    } catch (e: any) { setMsg(`Sync failed (data kept on device): ${e.message ?? e}`); } finally { setBusy(false); }
  };

  const capturePhoto = async (file: File) => {
    if (!open) return;
    let pos: { lat: number; lon: number; accuracy_m: number } | null = null;
    try { pos = await locate(10000); } catch { pos = null; }
    const p: PhotoRec = { id: uuid(), submissionId: open.id, projectId: open.projectId, blob: file, name: file.name || "photo.jpg",
      takenAt: new Date().toISOString(), lat: pos?.lat ?? null, lon: pos?.lon ?? null, accuracy: pos?.accuracy_m ?? null,
      caption: "", uploaded: false };
    await idb.put("photos", p); refresh();
    setMsg(pos ? `Photo saved with position ±${pos.accuracy_m} m.` : "Photo saved without a position (location unavailable).");
  };

  const d = open;
  const g = d?.data.gps as any;
  const soil = (d?.data.soil ?? {}) as any, stream = (d?.data.stream ?? {}) as any, land = (d?.data.land_remarks ?? {}) as any;
  const meas = (d?.data.measurements ?? {}) as Record<string, { value: number; unit: string }>;
  const fb = (d?.data.community_feedback ?? []) as any[], hz = (d?.data.hazards ?? []) as any[];

  return (
    <div className="mx-auto min-h-screen max-w-xl bg-navy-50 pb-24">
      <header className="sticky top-0 z-10 bg-navy-900 px-4 py-3 text-white">
        <div className="flex items-center justify-between">
          <div><div className="font-bold">JALNIVA Field</div><div className="text-xs text-teal-100">{ident ? ident.name : "No surveyor on this device"}</div></div>
          <span className={`rounded px-2 py-0.5 text-xs font-medium ${online ? "bg-good-bg text-good" : "bg-warn-bg text-warn"}`}>{online ? "● Online" : "○ Offline"}</span>
        </div>
        <div className="mt-2 flex gap-2 text-sm">
          <button onClick={download} disabled={busy || !online} className="rounded bg-teal-700 px-3 py-1.5 disabled:opacity-50">Download visits</button>
          <button onClick={sync} disabled={busy} className="rounded bg-teal-700 px-3 py-1.5 disabled:opacity-50">Sync ({outbox.length} queued)</button>
          <Link to="/" className="ml-auto self-center text-xs underline">Dashboard</Link>
        </div>
      </header>
      {msg && <div role="status" className="m-3 rounded-md bg-info-bg p-3 text-sm text-info">{msg}</div>}
      {!d ? (
        <main className="space-y-3 p-3">
          <h1 className="text-lg font-semibold text-navy-900">Assigned visits</h1>
          {visits.length === 0 && <p className="rounded-md border border-dashed border-slate-300 p-4 text-sm text-slate-600">No visits on this device. Go online, sign in, and press “Download visits”.</p>}
          {visits.map((v) => {
            const dr = drafts.find((x) => x.assignmentId === v.id);
            return (
              <button key={v.id} onClick={() => startVisit(v)} className="block w-full rounded-lg border border-navy-100 bg-white p-3 text-left shadow-sm">
                <div className="flex justify-between"><strong>{v.candidate_code}</strong><span className="text-xs">{dr ? dr.status : v.status}</span></div>
                <div className="text-sm text-slate-600">{v.structure_type.replaceAll("_", " ")} · {v.latitude.toFixed(5)}, {v.longitude.toFixed(5)}{v.due_on ? ` · due ${v.due_on}` : ""}</div>
                {v.instructions && <div className="mt-1 text-xs text-slate-500">{v.instructions}</div>}
                {v.demonstration_site && <div className="mt-1 text-xs text-warn">! Demonstration site record</div>}
              </button>);
          })}
          {drafts.some((x) => x.status === "conflict" || x.status === "rejected") && (
            <p className="text-sm text-critical">Some submissions need attention: open them to resolve.</p>)}
        </main>
      ) : (
        <main className="space-y-4 p-3">
          <button onClick={() => setOpen(null)} className="text-sm underline">← Visits</button>
          <h1 className="text-lg font-semibold text-navy-900">{d.candidateCode} <span className="text-sm font-normal">({d.status}, rev {d.serverRevision})</span></h1>
          {d.status === "conflict" && d.conflict && (
            <div className="space-y-2 rounded-md bg-serious-bg p-3 text-sm text-serious">
              <p>Changed on the server too: {d.conflict.sections.join(", ")}.</p>
              <div className="flex gap-2">
                <button className="rounded bg-white px-2 py-1" onClick={() => save(resolveConflict(d, "mine"))}>Keep mine</button>
                <button className="rounded bg-white px-2 py-1" onClick={() => save(resolveConflict(d, "server"))}>Use server's</button>
              </div>
            </div>)}
          {d.status === "rejected" && <p className="rounded-md bg-critical-bg p-3 text-sm text-critical">Rejected: {d.error}</p>}
          <section className="space-y-2 rounded-lg bg-white p-3">
            <h2 className="font-semibold">Location</h2>
            {g ? <p className="text-sm">{g.lat.toFixed(6)}, {g.lon.toFixed(6)} · ±{g.accuracy_m} m · {g.captured_at.slice(0, 16).replace("T", " ")}
              {g.accuracy_m > 15 && <span className="block text-warn">! Accuracy worse than 15 m; capture again in the open if you can.</span>}</p>
              : <p className="text-sm text-slate-600">No position yet.</p>}
            <button className="rounded bg-teal-700 px-3 py-2 text-white" onClick={async () => {
              try { set("gps", { ...(await locate()), source: "device" }); } catch (e: any) { setMsg(e.message); }
            }}>Capture GPS</button>
            <details className="text-sm"><summary className="cursor-pointer text-teal-800">Enter position manually (no GPS fix)</summary>
              <form className="mt-2 grid grid-cols-3 gap-2" onSubmit={(e) => {
                e.preventDefault();
                const f = new FormData(e.currentTarget);
                const lat = Number(f.get("lat")), lon = Number(f.get("lon")), acc = Number(f.get("acc"));
                if (!Number.isFinite(lat) || !Number.isFinite(lon) || !(acc > 0)) { setMsg("Enter latitude, longitude and an honest accuracy estimate."); return; }
                set("gps", { lat, lon, accuracy_m: acc, captured_at: new Date().toISOString(), source: "manual" });
              }}>
                <input name="lat" aria-label="Latitude" placeholder="Latitude" inputMode="decimal" className={box} />
                <input name="lon" aria-label="Longitude" placeholder="Longitude" inputMode="decimal" className={box} />
                <input name="acc" aria-label="Accuracy in metres" placeholder="± m" inputMode="decimal" className={box} />
                <button className="col-span-3 rounded border px-2 py-1">Use this position (recorded as manual)</button>
              </form>
            </details>
            {g?.source === "manual" && <p className="text-xs text-warn">! Position entered manually.</p>}
          </section>
          <section className="space-y-2 rounded-lg bg-white p-3">
            <h2 className="font-semibold">Survey measurements</h2>
            {[["channel_width_m", "Channel width", "m"], ["bank_height_m", "Bank height", "m"], ["terrain_slope_pct", "Terrain slope", "%"],
              ["gw_depth_m", "Well water depth", "m"]].map(([k, label, unit]) => (
              <label key={k} className="block text-sm"><span className="font-medium">{label} ({unit})</span>
                <input type="number" inputMode="decimal" className={box} value={meas[k]?.value ?? ""}
                  onChange={(e) => set("measurements", { ...meas, [k]: e.target.value === "" ? undefined : { value: Number(e.target.value), unit, method: "tape/level" } })} /></label>))}
          </section>
          <section className="space-y-2 rounded-lg bg-white p-3">
            <h2 className="font-semibold">Soil</h2>
            {sel(soil.hsg ?? "", ["A", "B", "C", "D"], (v) => set("soil", { ...soil, hsg: v || undefined }), "Hydrologic soil group (field judgement)")}
            <label className="block text-sm"><span className="font-medium">Texture</span><input className={box} value={soil.texture ?? ""} onChange={(e) => set("soil", { ...soil, texture: e.target.value })} /></label>
          </section>
          <section className="space-y-2 rounded-lg bg-white p-3">
            <h2 className="font-semibold">Stream</h2>
            {sel(stream.flow_status ?? "", ["perennial", "seasonal", "ephemeral", "dry", "unknown"], (v) => set("stream", { ...stream, flow_status: v || undefined }), "Flow status")}
            <label className="block text-sm"><span className="font-medium">Flood marks above bed (m)</span>
              <input type="number" inputMode="decimal" className={box} value={stream.flow_marks_m ?? ""} onChange={(e) => set("stream", { ...stream, flow_marks_m: e.target.value === "" ? undefined : Number(e.target.value) })} /></label>
          </section>
          <section className="space-y-2 rounded-lg bg-white p-3">
            <h2 className="font-semibold">Land verification remarks</h2>
            {sel(land.ownership_observed ?? "", ["government", "private", "community", "mixed", "unknown"], (v) => set("land_remarks", { ...land, ownership_observed: v || undefined }), "Ownership as observed (not a title check)")}
            <label className="block text-sm"><span className="font-medium">Access / encroachment notes</span><textarea className={box} value={land.notes ?? ""} onChange={(e) => set("land_remarks", { ...land, notes: e.target.value })} /></label>
          </section>
          <section className="space-y-2 rounded-lg bg-white p-3">
            <h2 className="font-semibold">Community feedback</h2>
            <p className="text-xs text-slate-500">Record groups and views, not personal names.</p>
            {fb.map((x, i) => <p key={i} className="text-sm">• {x.group}: {x.summary}{x.consent_noted ? " (consent noted)" : ""}</p>)}
            <button className="rounded border px-2 py-1 text-sm" onClick={() => {
              const group = prompt("Group (e.g. farmers' meeting)"); const summary = group && prompt("Summary of views");
              if (group && summary) set("community_feedback", [...fb, { group, summary, consent_noted: confirm("Was consent to record noted?") }]);
            }}>Add feedback</button>
          </section>
          <section className="space-y-2 rounded-lg bg-white p-3">
            <h2 className="font-semibold">Hazards observed</h2>
            {hz.map((x, i) => <p key={i} className="text-sm">• {x.type} ({x.severity})</p>)}
            <button className="rounded border px-2 py-1 text-sm" onClick={() => {
              const type = prompt("Hazard (e.g. bank erosion, landslip)"); const sev = type && prompt("Severity: low, medium or high", "medium");
              if (type && sev && ["low", "medium", "high"].includes(sev)) set("hazards", [...hz, { type, severity: sev }]);
            }}>Add hazard</button>
          </section>
          {ident?.canRecommend && (
            <section className="space-y-2 rounded-lg bg-white p-3">
              <h2 className="font-semibold">Engineer recommendation</h2>
              <textarea className={box} value={(d.data.recommendation as any)?.remarks ?? ""}
                onChange={(e) => set("recommendation", { ...(d.data.recommendation as any), remarks: e.target.value })} />
            </section>)}
          <section className="space-y-2 rounded-lg bg-white p-3">
            <h2 className="font-semibold">Geotagged photographs</h2>
            <input type="file" accept="image/*" capture="environment" onChange={(e) => e.target.files?.[0] && capturePhoto(e.target.files[0])} />
            <ul className="text-sm">{photos.filter((p) => p.submissionId === d.id).map((p) => (
              <li key={p.id}>• {p.name} · {p.lat != null ? `±${p.accuracy} m` : "no position"} · {p.uploaded ? "uploaded" : "waiting"}</li>))}</ul>
          </section>
          <section className="space-y-2 rounded-lg bg-white p-3">
            <h2 className="font-semibold">Notes</h2>
            <textarea className={box} value={(d.data.notes as string) ?? ""} onChange={(e) => set("notes", e.target.value)} />
          </section>
          <div className="fixed inset-x-0 bottom-0 mx-auto flex max-w-xl gap-2 border-t bg-white p-3">
            <span className="self-center text-xs text-slate-500">Saved on device · {d.dirty.length} changed section(s)</span>
            <button onClick={queue} disabled={d.status === "queued" || d.status === "conflict" || (!d.dirty.length && d.serverRevision > 0)} className="ml-auto rounded bg-teal-700 px-4 py-2 text-white disabled:opacity-50">Queue for sync</button>
          </div>
        </main>
      )}
    </div>
  );
}
