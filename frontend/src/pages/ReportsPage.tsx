/** Report generation (M32): preliminary DPRs for a site, a village or the district. */
import { useState } from "react";
import { download, post, useApi } from "../api/useApi";
import { can } from "../auth/access";
import { useAuth } from "../auth/AuthContext";
import { Async, Btn, DataTable, Empty, ErrorBox, Input, KV, Notice, PageHeader, Panel, Pill, Select } from "../components/kit";
import { type Geo } from "../components/MapView";
import { useBase, useProject } from "../project/ProjectContext";

/* eslint-disable @typescript-eslint/no-explicit-any */
interface Ver { version: number; status: string; status_line: string; gap_count: number; uses_demonstration_data: boolean; compiled_at: string; reviewer_designation: string | null }
interface Rep { id: string; title: string; scope: string; current_version: number; version: Ver; versions: Ver[]; content?: any }

export function ReportsPage() {
  const base = useBase();
  const { project } = useProject();
  const { me, membership } = useAuth();
  const list = useApi<Rep[]>(base && `${base}/dpr`);
  const sites = useApi<Geo>(base && `${base}/layers/candidate-sites?limit=5000`);
  const [sel, setSel] = useState<string | null>(null);
  const rep = useApi<Rep>(base && sel ? `${base}/dpr/${sel}` : null);
  const [scope, setScope] = useState("site");
  const [site, setSite] = useState("");
  const [village, setVillage] = useState("");
  const [designation, setDesignation] = useState("");
  const [notes, setNotes] = useState("");
  const [err, setErr] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);
  const mayDraft = can(me, membership, "report:draft");
  const mayApprove = can(me, membership, "report:approve");

  const run = async (f: () => Promise<unknown>) => {
    setBusy(true); setErr(null);
    try { await f(); list.reload(); rep.reload(); } catch (e) { setErr(e); } finally { setBusy(false); }
  };
  const create = () => run(async () => {
    const r = await post<Rep>(`${base}/dpr`, { scope, candidate_site_id: scope === "site" ? site || undefined : undefined,
      village: scope === "village" ? village : undefined });
    setSel(r.id);
  });
  const siteOpts = (sites.data?.features ?? []).map((f) => ({ value: String(f.id), label: String(f.properties?.candidate_code ?? f.id) }))
    .sort((a, b) => a.label.localeCompare(b.label));

  return (
    <>
      <PageHeader title="Reports (preliminary DPR)" subtitle="Compiled from stored records; gaps are marked, never filled in. Unapproved versions export as PRELIMINARY DRAFT." />
      <ErrorBox error={err} />
      <div className="grid gap-4 lg:grid-cols-[1fr_22rem]">
        <Panel title="Reports">
          <Async state={list} empty={(l) => (l.length ? null : "No reports yet.")}>
            {(l) => (
              <DataTable rows={l} rowKey={(r) => r.id} selected={sel} onRowClick={(r) => setSel(r.id)} columns={[
                { key: "title", label: "Report" }, { key: "scope", label: "Scope" },
                { key: "v", label: "Version", align: "right", value: (r) => r.current_version },
                { key: "status", label: "Status", value: (r) => r.version.status, render: (r) => <Pill value={r.version.status} /> },
                { key: "gaps", label: "Gaps", align: "right", value: (r) => r.version.gap_count },
              ]} />
            )}
          </Async>
        </Panel>
        <Panel title="New report">
          {!mayDraft ? <Notice>Your role cannot compile reports.</Notice> : (
            <div className="space-y-2">
              <Select label="Scope" value={scope} onChange={setScope} options={[{ value: "site", label: "Individual site" },
                { value: "village", label: "Village plan" }, { value: "district", label: "District master plan" }]} />
              {scope === "site" && <Select label="Site" value={site} onChange={setSite} options={[{ value: "", label: "Choose a site…" }, ...siteOpts]} />}
              {scope === "village" && <Input label="Village (as named in the boundary layer)" value={village} onChange={(e) => setVillage(e.target.value)} />}
              {scope === "district" && <p className="text-sm text-slate-600">District: {project?.district ?? "not recorded on the project"}</p>}
              <Btn disabled={busy || (scope === "site" && !site) || (scope === "village" && !village)} onClick={create}>{busy ? "Compiling…" : "Compile report"}</Btn>
            </div>
          )}
        </Panel>
      </div>
      {!sel ? <Empty>Select a report to see its versions and content.</Empty> : (
        <Async state={rep}>
          {(r) => (
            <Panel title={r.title} actions={
              <div className="flex flex-wrap gap-2">
                <Btn variant="secondary" onClick={() => download(`${base}/dpr/${r.id}/export.pdf`, `DPR_${r.scope}_v${r.current_version}.pdf`).catch(setErr)}>PDF</Btn>
                <Btn variant="secondary" onClick={() => download(`${base}/dpr/${r.id}/export.docx`, `DPR_${r.scope}_v${r.current_version}.docx`).catch(setErr)}>DOCX</Btn>
                {mayDraft && <Btn variant="secondary" disabled={busy} onClick={() => run(() => post(`${base}/dpr/${r.id}/compile`))}>Recompile</Btn>}
              </div>}>
              <Notice tone={r.version.status === "approved" ? "good" : "warn"}>{r.version.status_line}</Notice>
              {r.version.uses_demonstration_data && <div className="mt-2"><Notice tone="warn">This version uses DEMONSTRATION data.</Notice></div>}
              <div className="mt-3 grid gap-4 lg:grid-cols-2">
                <div>
                  <h3 className="mb-1 font-medium text-navy-900">Versions</h3>
                  <ul className="space-y-1 text-sm">{r.versions.map((v) => <li key={v.version}>v{v.version} <Pill value={v.status} /> · {v.compiled_at.slice(0, 16).replace("T", " ")} · {v.gap_count} gaps</li>)}</ul>
                </div>
                <div className="space-y-2">
                  <h3 className="font-medium text-navy-900">Review</h3>
                  {["draft", "returned"].includes(r.version.status) && mayDraft &&
                    <Btn disabled={busy} onClick={() => run(() => post(`${base}/dpr/${r.id}/versions/${r.current_version}/submit`))}>Submit v{r.current_version} for review</Btn>}
                  {r.version.status === "in_review" && (mayApprove ? (
                    <div className="space-y-2">
                      <Input label="Your designation" value={designation} onChange={(e) => setDesignation(e.target.value)} />
                      <Input label="Notes (required to return, or to approve demonstration data)" value={notes} onChange={(e) => setNotes(e.target.value)} />
                      <div className="flex gap-2">
                        <Btn disabled={busy || designation.length < 3} onClick={() => run(() => post(`${base}/dpr/${r.id}/versions/${r.current_version}/review`, { decision: "approve", reviewer_designation: designation, notes: notes || undefined }))}>Approve</Btn>
                        <Btn variant="danger" disabled={busy || designation.length < 3} onClick={() => run(() => post(`${base}/dpr/${r.id}/versions/${r.current_version}/review`, { decision: "return", reviewer_designation: designation, notes }))}>Return</Btn>
                      </div>
                      <p className="text-xs text-slate-500">The reviewer must be someone other than the compiler and submitter.</p>
                    </div>) : <p className="text-sm text-slate-600">Awaiting review by an officer.</p>)}
                </div>
              </div>
              <h3 className="mb-1 mt-4 font-medium text-navy-900">Contents</h3>
              <ol className="space-y-1 text-sm">
                {r.content?.sections.map((s: any) => {
                  const gaps = s.blocks.filter((b: any) => b.type === "gap").length;
                  return (
                    <li key={s.id}>
                      <details>
                        <summary className="cursor-pointer">{s.number}. {s.title} {gaps ? <Pill value={`${gaps} gap(s)`} /> : <Pill value="complete" />}</summary>
                        <div className="ml-4 mt-1 space-y-1 text-slate-700">
                          {s.blocks.filter((b: any) => ["para", "gap", "warning"].includes(b.type)).map((b: any, i: number) => (
                            <p key={i} className={b.type === "gap" ? "bg-warn-bg px-1" : b.type === "warning" ? "text-critical" : ""}>{b.text}</p>))}
                          {s.sources.length > 0 && <KV rows={[["Sources", s.sources.join("; ")]]} />}
                        </div>
                      </details>
                    </li>
                  );
                })}
              </ol>
            </Panel>
          )}
        </Async>
      )}
    </>
  );
}
