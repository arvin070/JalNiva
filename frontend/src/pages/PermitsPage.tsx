/** Permission tracker (M31): dashboard, cases, workflow actions, immutable history. */
import { useState } from "react";
import { post, useApi } from "../api/useApi";
import { Async, Btn, DataTable, Empty, ErrorBox, Input, KV, Notice, PageHeader, Panel, Pill, Stat, Tabs, date, fmt } from "../components/kit";
import { useBase } from "../project/ProjectContext";

/* eslint-disable @typescript-eslint/no-explicit-any */
interface Workflow { stages: Record<string, string>; actions: Record<string, { from: string[]; to: string | null; permission: string }> }
interface CaseRow { id: string; rule_id: string; title: string; department: string; internal_stage: string; internal_stage_label: string;
  official_status: { status: string }; days_in_stage: number; next_deadline: { what: string; on: string | null; overdue: boolean } | null;
  missing_documents: unknown[]; blocked_by: unknown[]; candidate_site_id: string | null }

const FIELDS: Record<string, [string, string, string?][]> = {
  remark: [["remarks", "Remark"]],
  return_internal: [["remarks", "What must change"]],
  revise_documents: [["remarks", "Reason"]],
  withdraw: [["remarks", "Reason for withdrawal"]],
  record_submission: [["submitted_on", "Submitted on", "date"], ["reference", "Application / inward reference"], ["office", "Office"]],
  record_department_verification: [["event_date", "Date", "date"], ["summary", "What the department did"]],
  record_objection: [["received_on", "Received on", "date"], ["reference", "Objection letter reference"], ["summary", "Objection summary"]],
  record_resubmission: [["submitted_on", "Resubmitted on", "date"], ["reference", "Reference"], ["summary", "Response to objection"]],
  record_decision: [["outcome", "Outcome (granted / granted_with_conditions / rejected / not_required)"], ["order_reference", "Order reference"],
    ["order_date", "Order date", "date"], ["issuing_officer_designation", "Issuing officer designation"], ["evidence_document_id", "Order document id (from Documents)"]],
  verify_decision: [["officer_designation", "Your designation"], ["remarks", "Remarks"]],
  reject_decision_record: [["remarks", "Why the record is not supported"]],
  reopen: [["remarks", "Reason"], ["reference", "Reference"], ["officer_designation", "Your designation"]],
  set_deadlines: [["target_submission_on", "Target submission date", "date"], ["response_due_on", "Department response due", "date"], ["deadline_source", "Source of these dates"]],
};
const SKIP = new Set(["assign", "set_dependencies", "link_evidence"]);

export function PermitsPage() {
  const base = useBase();
  const [tab, setTab] = useState<"dashboard" | "cases">("dashboard");
  const dash = useApi<any>(base && `${base}/permit-dashboard`);
  const cases = useApi<CaseRow[]>(base && `${base}/permit-cases`);
  const wf = useApi<Workflow>("/permits/workflow");
  const [sel, setSel] = useState<string | null>(null);
  const one = useApi<any>(base && sel ? `${base}/permit-cases/${sel}` : null);
  const [action, setAction] = useState<string | null>(null);
  const [form, setForm] = useState<Record<string, string>>({});
  const [err, setErr] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  const allowed = one.data && wf.data ? Object.entries(wf.data.actions)
    .filter(([a, d]) => d.from.includes(one.data.internal_stage) && !SKIP.has(a)).map(([a]) => a) : [];
  const act = async () => {
    if (!action || !sel) return;
    setBusy(true); setErr(null);
    const body: Record<string, unknown> = { action };
    for (const [k, v] of Object.entries(form)) if (v) body[k] = v;
    if (body.evidence_document_id) { body.evidence = [{ document_id: body.evidence_document_id }]; delete body.evidence_document_id; }
    try { await post(`${base}/permit-cases/${sel}/actions`, body); setAction(null); setForm({}); one.reload(); cases.reload(); dash.reload(); }
    catch (e) { setErr(e); } finally { setBusy(false); }
  };
  const openFromChecklist = async () => {
    setErr(null);
    try {
      const ids = [...new Set((cases.data ?? []).map((c) => c.candidate_site_id).filter(Boolean))];
      if (!ids.length) { setErr(new Error("Open cases from a candidate's permission checklist via the API first, or run the M18 checklist.")); return; }
      await post(`${base}/permit-cases/from-checklist`, { candidate_ids: ids }); cases.reload(); dash.reload();
    } catch (e) { setErr(e); }
  };

  return (
    <>
      <PageHeader title="Permission tracker" subtitle="Internal workflow for each permission requirement, kept apart from the official status."
        actions={<Btn variant="secondary" onClick={openFromChecklist}>Refresh cases from checklist</Btn>} />
      <Notice>Internal stages are tracking only. A permission shows as officially decided only when a decision order is attached and verified by a different officer.</Notice>
      <ErrorBox error={err} />
      <Tabs value={tab} onChange={setTab} tabs={[{ key: "dashboard", label: "Dashboard" }, { key: "cases", label: "Cases" }]} />
      {tab === "dashboard" && (
        <Async state={dash}>
          {(d) => (
            <div className="space-y-4">
              <div className="grid grid-cols-2 gap-3 md:grid-cols-5">
                <Stat label="Cases" value={d.totals.cases} /><Stat label="Open" value={d.totals.open} />
                <Stat label="Overdue" value={d.totals.overdue} /><Stat label="Officially decided" value={d.totals.officially_decided} />
                <Stat label="Missing documents" value={d.missing_documents.length} />
              </div>
              <div className="grid gap-4 lg:grid-cols-2">
                <Panel title="By internal stage">
                  {Object.keys(d.by_internal_stage).length === 0 ? <Empty>No open cases.</Empty> : (
                    <DataTable searchable={false} rows={Object.entries(d.by_internal_stage) as [string, any][]} rowKey={([k]) => k} columns={[
                      { key: "s", label: "Stage", render: ([, v]) => v.label, value: ([k]) => k },
                      { key: "c", label: "Cases", align: "right", value: ([, v]) => v.count },
                      { key: "m", label: "Mean days", align: "right", value: ([, v]) => v.mean_days },
                      { key: "x", label: "Max days", align: "right", value: ([, v]) => v.max_days },
                    ]} />)}
                </Panel>
                <Panel title="Responsible departments">
                  <DataTable searchable={false} rows={d.departments} rowKey={(x: any) => x.department} columns={[
                    { key: "department", label: "Department", value: (x: any) => x.department.replaceAll("_", " ") },
                    { key: "open", label: "Open", align: "right" }, { key: "with_department", label: "With dept.", align: "right" },
                    { key: "objections", label: "Objections", align: "right" }, { key: "overdue", label: "Overdue", align: "right" },
                    { key: "missing_documents", label: "Missing docs", align: "right" },
                  ]} />
                </Panel>
              </div>
              <Panel title="Bottlenecks">
                <div className="grid gap-3 text-sm md:grid-cols-3">
                  <div><h3 className="font-medium">Holding up other cases</h3>
                    {d.bottlenecks.blocking_others.length ? <ul className="list-disc pl-5">{d.bottlenecks.blocking_others.map((b: any) => <li key={b.case_id}>{b.rule_id} ({b.department}) holds up {b.holds_up}</li>)}</ul> : <p className="text-slate-500">None</p>}</div>
                  <div><h3 className="font-medium">Longest in stage</h3>
                    <ul className="list-disc pl-5">{d.bottlenecks.longest_in_stage.map((b: any) => <li key={b.id}>{b.rule_id}: {b.days_in_stage} d at {b.internal_stage.replaceAll("_", " ")}</li>)}</ul></div>
                  <div><h3 className="font-medium">Needs attention</h3>
                    <ul className="list-disc pl-5"><li>{d.bottlenecks.overdue.length} overdue</li><li>{d.bottlenecks.open_objections.length} open objection(s)</li>
                      <li>{d.bottlenecks.awaiting_decision_verification.length} decision(s) awaiting verification</li><li>{d.bottlenecks.unassigned.length} unassigned</li></ul></div>
                </div>
              </Panel>
              <Panel title="Missing documents">
                <DataTable rows={d.missing_documents} rowKey={(m: any) => `${m.case_id}-${m.document_id}`} empty="No missing documents." columns={[
                  { key: "rule_id", label: "Requirement" }, { key: "department", label: "Department" }, { key: "name", label: "Document" },
                ]} />
              </Panel>
            </div>
          )}
        </Async>
      )}
      {tab === "cases" && (
        <div className="grid gap-4 xl:grid-cols-[1fr_28rem]">
          <Panel title="Cases">
            <Async state={cases} empty={(c) => (c.length ? null : "No permission cases yet.")}>
              {(c) => (
                <DataTable rows={c} rowKey={(x) => x.id} selected={sel} onRowClick={(x) => { setSel(x.id); setAction(null); }} columns={[
                  { key: "rule_id", label: "Requirement" }, { key: "department", label: "Department", value: (x) => x.department.replaceAll("_", " ") },
                  { key: "internal_stage", label: "Internal stage", render: (x) => <Pill value={x.internal_stage} /> },
                  { key: "official", label: "Official status", value: (x) => x.official_status.status, render: (x) => <Pill value={x.official_status.status} /> },
                  { key: "days", label: "Days", align: "right", value: (x) => x.days_in_stage },
                  { key: "due", label: "Next deadline", value: (x) => x.next_deadline?.on ?? "—",
                    render: (x) => x.next_deadline ? (x.next_deadline.overdue ? <Pill value={`overdue ${x.next_deadline.on}`} /> : (x.next_deadline.on ?? "not set")) : "—" },
                  { key: "blocked", label: "Blocked by", align: "right", value: (x) => x.blocked_by.length },
                ]} />
              )}
            </Async>
          </Panel>
          {!sel ? <Empty>Select a case.</Empty> : (
            <Async state={one}>
              {(c) => (
                <Panel title={`${c.rule_id}: ${c.title}`}>
                  <KV rows={[["Internal stage", <><Pill value={c.internal_stage} /> <span className="text-xs text-slate-500">{c.internal_stage_label}</span></>],
                    ["Official status", <Pill value={c.official_status.status} />], ["Authority", c.authority_designation],
                    ["Cycle", c.cycle], ["Days in stage", c.days_in_stage],
                    ["Next deadline", c.next_deadline ? `${c.next_deadline.what}: ${c.next_deadline.on ?? "not set"}` : "—"]]} />
                  {c.official_status.warning && <div className="mt-2"><Notice tone="warn">{c.official_status.warning}</Notice></div>}
                  {c.missing_documents.length > 0 && <div className="mt-2"><Notice tone="serious">Missing: {c.missing_documents.map((m: any) => m.name).join("; ")}</Notice></div>}
                  {c.blocked_by.length > 0 && <div className="mt-2"><Notice tone="warn">Waiting on: {c.blocked_by.map((b: any) => `${b.rule_id} (${b.basis})`).join("; ")}</Notice></div>}
                  <h3 className="mt-4 font-medium text-navy-900">Actions</h3>
                  <div className="mt-1 flex flex-wrap gap-1">
                    {allowed.map((a) => <Btn key={a} variant={action === a ? "primary" : "secondary"} onClick={() => { setAction(a); setForm({}); }}>{a.replaceAll("_", " ")}</Btn>)}
                  </div>
                  {action && (
                    <form className="mt-3 space-y-2 rounded border border-navy-100 p-3" onSubmit={(e) => { e.preventDefault(); act(); }}>
                      {(FIELDS[action] ?? []).map(([k, label, type]) => (
                        <Input key={k} label={label} type={type ?? "text"} value={form[k] ?? ""} onChange={(e) => setForm({ ...form, [k]: e.target.value })} />
                      ))}
                      {!FIELDS[action] && <p className="text-sm text-slate-600">No details needed.</p>}
                      <Btn type="submit" disabled={busy}>{busy ? "Saving…" : `Record: ${action.replaceAll("_", " ")}`}</Btn>
                    </form>
                  )}
                  <h3 className="mt-4 font-medium text-navy-900">History {c.chain?.intact ? <Pill value="hash chain verified" /> : <Pill value="hash chain broken" />}</h3>
                  <ol className="mt-1 space-y-1 text-xs">
                    {c.history.map((e: any) => (
                      <li key={e.seq} className="border-l-2 border-teal-500 pl-2">
                        <strong>{e.seq}. {e.action.replaceAll("_", " ")}</strong> · {date(e.occurred_at)} · {e.actor_role ?? "system"}
                        {e.from_stage !== e.to_stage && e.from_stage ? ` · ${e.from_stage} → ${e.to_stage}` : ""}
                        {e.payload?.remarks ? <div className="text-slate-600">“{e.payload.remarks}”</div> : null}
                      </li>
                    ))}
                  </ol>
                  <p className="mt-2 text-xs text-slate-500">{fmt(c.evidence?.length ?? 0)} evidence file(s) pinned with checksums.</p>
                </Panel>
              )}
            </Async>
          )}
        </div>
      )}
    </>
  );
}
