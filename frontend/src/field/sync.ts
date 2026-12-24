/** Offline sync logic for field submissions. Pure functions are unit-tested; `runSync`
 * performs the network I/O against /field/sync and photo uploads. */

export const SECTIONS = ["gps", "measurements", "soil", "stream", "land_remarks", "community_feedback",
  "hazards", "recommendation", "notes"] as const;
export type Section = (typeof SECTIONS)[number];

export interface Draft {
  id: string;                 // client UUID = server submission id
  projectId: string;
  candidateSiteId: string;
  candidateCode: string;
  assignmentId: string | null;
  surveyorId: string;         // identity recorded on the device
  capturedAt: string;
  data: Partial<Record<Section, unknown>>;
  serverRevision: number;     // last revision acknowledged by the server (0 = never synced)
  dirty: Section[];           // sections changed since the last acknowledged revision
  status: "draft" | "queued" | "synced" | "conflict" | "rejected";
  conflict?: { sections: string[]; serverRevision: number; serverData: Record<string, unknown> };
  error?: string;
  updatedAt: string;
}

export interface Op {
  seq?: number;
  op_id: string;
  projectId: string;
  submission_id: string;
  candidate_site_id: string;
  assignment_id: string | null;
  base_revision: number;
  changed_sections: Section[];
  captured_at: string;
  surveyor_id: string;
  data: Partial<Record<Section, unknown>>;
}

export interface OpResult {
  op_id: string; submission_id: string;
  result: "created" | "updated" | "merged" | "duplicate" | "conflict" | "rejected";
  revision?: number; error?: string; conflicting_sections?: string[];
  server_revision?: number; server_data?: Record<string, unknown>;
}

export const uuid = () => crypto.randomUUID();

/** Mark sections as changed after a local edit. */
export function editDraft(d: Draft, section: Section, value: unknown, now = new Date().toISOString()): Draft {
  const dirty = d.dirty.includes(section) ? d.dirty : [...d.dirty, section];
  return { ...d, data: { ...d.data, [section]: value }, dirty, status: d.status === "conflict" ? "conflict" : d.status === "queued" ? "queued" : "draft", updatedAt: now };
}

/** Build the queued operation for a draft: only the changed sections are sent. */
export function makeOp(d: Draft): Op {
  const changed = d.serverRevision === 0 ? (Object.keys(d.data) as Section[]) : d.dirty;
  return {
    op_id: uuid(), projectId: d.projectId, submission_id: d.id, candidate_site_id: d.candidateSiteId,
    assignment_id: d.assignmentId, base_revision: d.serverRevision, changed_sections: changed,
    captured_at: d.capturedAt, surveyor_id: d.surveyorId,
    data: Object.fromEntries(changed.map((s) => [s, d.data[s]])),
  };
}

/** Fold one server outcome back into the draft. */
export function applyResult(d: Draft, r: OpResult, sent: Op): Draft {
  switch (r.result) {
    case "created": case "updated": case "merged": case "duplicate": {
      const stillDirty = d.dirty.filter((s) => !sent.changed_sections.includes(s));
      return { ...d, serverRevision: r.revision ?? d.serverRevision, dirty: stillDirty,
        status: stillDirty.length ? "draft" : "synced", conflict: undefined, error: undefined };
    }
    case "conflict":
      return { ...d, status: "conflict", conflict: { sections: r.conflicting_sections ?? [],
        serverRevision: r.server_revision ?? d.serverRevision, serverData: r.server_data ?? {} } };
    default:
      return { ...d, status: "rejected", error: r.error ?? "rejected by the server" };
  }
}

/** Resolve a conflict: keep the device's values (resent on the server's revision) or take
 * the server's values for the conflicting sections. */
export function resolveConflict(d: Draft, keep: "mine" | "server"): Draft {
  if (!d.conflict) return d;
  const c = d.conflict;
  if (keep === "mine") {
    return { ...d, serverRevision: c.serverRevision, status: "draft", conflict: undefined };
  }
  const data = { ...d.data };
  for (const s of c.sections) data[s as Section] = c.serverData[s];
  return { ...d, data, serverRevision: c.serverRevision, dirty: d.dirty.filter((s) => !c.sections.includes(s)),
    status: "draft", conflict: undefined };
}

export interface PhotoRec {
  id: string; submissionId: string; projectId: string; blob: Blob; name: string;
  takenAt: string; lat: number | null; lon: number | null; accuracy: number | null;
  caption: string; uploaded: boolean; error?: string;
}

/** GPS fix with accuracy; rejects after `timeout` ms. */
export function locate(timeout = 20000): Promise<{ lat: number; lon: number; accuracy_m: number; captured_at: string }> {
  return new Promise((resolve, reject) => {
    if (!("geolocation" in navigator)) { reject(new Error("This device has no location service")); return; }
    navigator.geolocation.getCurrentPosition(
      (p) => resolve({ lat: p.coords.latitude, lon: p.coords.longitude, accuracy_m: Math.round(p.coords.accuracy * 10) / 10,
        captured_at: new Date(p.timestamp).toISOString() }),
      (e) => reject(new Error(e.message || "Location unavailable")),
      { enableHighAccuracy: true, timeout, maximumAge: 0 });
  });
}
