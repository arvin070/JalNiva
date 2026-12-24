/** Field verification dashboard: recorded surveys, verification, and sites still to visit. */
import { useMemo, useState } from "react";
import { post, useApi } from "../api/useApi";
import { can } from "../auth/access";
import { useAuth } from "../auth/AuthContext";
import { Async, Btn, DataTable, ErrorBox, Input, KV, Notice, PageHeader, Panel, Pill, Select, Stat, date, fmt } from "../components/kit";
import { type Geo, Legend, type MapLayer, MapView } from "../components/MapView";
import { useBase } from "../project/ProjectContext";

/* eslint-disable @typescript-eslint/no-explicit-any */
export function FieldPage() {
  const base = useBase();
  const { me, membership } = useAuth();
  const surveys = useApi<Geo>(base && `${base}/layers/surveys?limit=5000`);
  const sites = useApi<Geo>(base && `${base}/layers/candidate-sites?limit=5000`);
  const feas = useApi<any>(base && `${base}/analysis-results/latest?kind=feasibility_decision`);
  const [sel, setSel] = useState<any>(null);
  const [err, setErr] = useState<unknown>(null);
  const mayVerify = can(me, membership, "survey:verify");
  const mayAssign = can(me, membership, "field:assign");
  const mayDecide = can(me, membership, "field:decide");
  const members = useApi<{ user_id: string; full_name: string; role: string }[]>(base && mayAssign ? `${base}/members` : null);
  const [site, setSite] = useState("");
  const [assignee, setAssignee] = useState("");
  const [due, setDue] = useState("");
  const [decision, setDecision] = useState("accept");
  const [reasons, setReasons] = useState("");
  const [designation, setDesignation] = useState("");
  const [outcome, setOutcome] = useState<any>(null);
  const siteInfo = useApi<any>(base && site ? `${base}/field/sites/${site}` : null);
  const assign = async () => {
    setErr(null);
    try { await post(`${base}/field/assignments`, { candidate_site_id: site, assignee_id: assignee, due_on: due || undefined }); setOutcome({ assigned: true }); }
    catch (e) { setErr(e); }
  };
  const decide = async () => {
    setErr(null);
    try { setOutcome(await post(`${base}/field/sites/${site}/decision`, { decision, reasons, officer_designation: designation }));
      siteInfo.reload(); surveys.reload(); }
    catch (e) { setErr(e); }
  };
  const siteOpts = [{ value: "", label: "Choose a site…" }, ...(sites.data?.features ?? []).map((f) => ({ value: String(f.id), label: String(f.properties?.candidate_code) }))
    .sort((a, b) => a.label.localeCompare(b.label))];

  const visited = new Set((surveys.data?.features ?? []).map((f) => String(f.properties?.candidate_site_id)));
  const toVisit = useMemo(() => Object.entries(feas.data?.result.candidates ?? {})
    .filter(([id, c]: [string, any]) => !visited.has(id) && c.status !== "not_suitable")
    .map(([id, c]: [string, any]) => ({ id, code: c.candidate_code, status: c.status, checks: (c.missing_evidence ?? []).length })),
  // eslint-disable-next-line react-hooks/exhaustive-deps
  [feas.data, surveys.data]);
  const feats = surveys.data?.features ?? [];
  const verified = feats.filter((f) => f.properties?.status === "verified").length;
  const layers: MapLayer[] = [
    { id: "sites", label: "Candidate sites", kind: "point", color: "#94a3b8", data: sites.data, visible: true, labelProp: "candidate_code" },
    { id: "surveys", label: "Survey records", kind: "point", color: "#0f766e", data: surveys.data, visible: true,
      colorMatch: { prop: "status", colors: { verified: "#1a7f37", submitted: "#d95f02", draft: "#7570b3" } } },
  ];
  const verify = async (id: string) => {
    setErr(null);
    try { await post(`${base}/layers/surveys/${id}/verify`); surveys.reload(); setSel(null); } catch (e) { setErr(e); }
  };

  return (
    <>
      <PageHeader title="Field verification" subtitle="Surveys recorded against candidate sites, their verification, and sites still awaiting a visit." />
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Stat label="Survey records" value={fmt(feats.length)} />
        <Stat label="Verified" value={fmt(verified)} />
        <Stat label="Awaiting verification" value={fmt(feats.length - verified)} />
        <Stat label="Evaluated sites not yet visited" value={feas.data ? fmt(toVisit.length) : "—"} />
      </div>
      <ErrorBox error={err ?? surveys.error} />
      <div className="grid gap-4 lg:grid-cols-[1fr_20rem]">
        <MapView layers={layers} height={460} onFeatureClick={(l, p, id) => l === "surveys" && setSel({ ...p, id })} />
        <div className="space-y-4">
          <Panel title="Legend"><Legend layers={layers} /></Panel>
          {sel && (
            <Panel title="Survey">
              <KV rows={[["Status", <Pill value={sel.status} />], ["Surveyed", date(sel.surveyed_at ?? sel.created_at)],
                ["GPS accuracy", sel.gps_accuracy_m != null ? `${fmt(sel.gps_accuracy_m, 1)} m` : "—"], ["Notes", sel.notes ?? "—"]]} />
              {mayVerify && sel.status !== "verified" && <div className="mt-2"><Btn onClick={() => verify(String(sel.id))}>Verify survey</Btn></div>}
            </Panel>
          )}
        </div>
      </div>
      <Panel title="Survey records">
        <Async state={surveys} empty={(s) => (s.features.length ? null : "No surveys recorded yet.")}>
          {(s) => (
            <DataTable rows={s.features} rowKey={(f) => String(f.id)} onRowClick={(f) => setSel({ ...f.properties, id: f.id })} columns={[
              { key: "site", label: "Site", value: (f) => sites.data?.features.find((x) => x.id === f.properties?.candidate_site_id)?.properties?.candidate_code ?? "—" },
              { key: "status", label: "Status", value: (f) => f.properties?.status, render: (f) => <Pill value={f.properties?.status} /> },
              { key: "gps", label: "GPS ± m", align: "right", value: (f) => f.properties?.gps_accuracy_m },
              { key: "when", label: "Recorded", value: (f) => date(f.properties?.surveyed_at ?? f.properties?.created_at) },
              { key: "demo", label: "Data", render: (f) => f.properties?.is_demo ? <Pill value="demonstration" /> : "recorded" },
            ]} />
          )}
        </Async>
      </Panel>
      <Panel title="Assign visits and record decisions">
        <div className="grid gap-4 lg:grid-cols-3">
          <div className="space-y-2">
            <Select label="Site" value={site} onChange={(v) => { setSite(v); setOutcome(null); }} options={siteOpts} />
            {site && (
              <Async state={siteInfo}>
                {(x) => (
                  <div className="space-y-1 text-sm">
                    <div>Site status: <Pill value={x.site_status ?? "candidate"} /></div>
                    <div>{x.submissions.length} field submission(s); {x.submissions.reduce((n: number, s: any) => n + s.photos.length, 0)} photo(s)</div>
                    {x.submissions.map((s: any) => <div key={s.id} className="text-xs text-slate-600">rev {s.revision} · <Pill value={s.status} /> · ±{fmt(s.gps_accuracy_m, 1)} m · {date(s.captured_at)}</div>)}
                    {Object.keys(x.field_parameters).length > 0 && <KV rows={Object.entries(x.field_parameters).map(([k, v]) => [k, String(v)])} />}
                  </div>
                )}
              </Async>
            )}
          </div>
          {mayAssign ? (
            <div className="space-y-2">
              <h3 className="font-medium">Assign a visit</h3>
              <Select label="Surveyor" value={assignee} onChange={setAssignee} options={[{ value: "", label: "Choose…" },
                ...(members.data ?? []).filter((m) => ["field_surveyor", "civil_engineer", "administrator"].includes(m.role))
                  .map((m) => ({ value: m.user_id, label: `${m.full_name} (${m.role.replaceAll("_", " ")})` }))]} />
              <Input label="Due on" type="date" value={due} onChange={(e) => setDue(e.target.value)} />
              <Btn disabled={!site || !assignee} onClick={assign}>Assign</Btn>
            </div>
          ) : <Notice>Your role cannot assign visits.</Notice>}
          {mayDecide ? (
            <div className="space-y-2">
              <h3 className="font-medium">Officer decision</h3>
              <Select label="Decision" value={decision} onChange={setDecision} options={[{ value: "accept", label: "Accept site" },
                { value: "reject", label: "Reject site" }, { value: "request_reassessment", label: "Request reassessment" }]} />
              <Input label="Reasons" value={reasons} onChange={(e) => setReasons(e.target.value)} />
              <Input label="Your designation" value={designation} onChange={(e) => setDesignation(e.target.value)} />
              <Btn disabled={!site || reasons.length < 5 || designation.length < 3} onClick={decide}>Record decision</Btn>
              <p className="text-xs text-slate-500">Accepting re-runs the site's structure recommendation and feasibility with the accepted field values.</p>
            </div>
          ) : <Notice>Only officers record site decisions.</Notice>}
        </div>
        {outcome?.recalculation?.rerun && (
          <div className="mt-3"><Notice tone="good">Recalculated: {outcome.recalculation.rerun.map((r: any) => r.kind.replaceAll("_", " ")).join(", ")}.
            {outcome.recalculation.needs_rerun.length > 0 && ` Re-run from their screens: ${outcome.recalculation.needs_rerun.map((r: any) => r.kind.replaceAll("_", " ")).join(", ")}.`}</Notice></div>
        )}
        {outcome?.assigned && <div className="mt-3"><Notice tone="good">Visit assigned; it appears in the surveyor's field app after “Download visits”.</Notice></div>}
      </Panel>
      <Panel title="Sites still to visit">
        {!feas.data ? <Notice>No feasibility evaluation stored; run M19 to list sites that need a field visit.</Notice> : (
          <DataTable rows={toVisit} rowKey={(r) => r.id} columns={[
            { key: "code", label: "Site" }, { key: "status", label: "Feasibility", render: (r) => <Pill value={r.status} /> },
            { key: "checks", label: "Evidence missing", align: "right" },
          ]} />
        )}
      </Panel>
    </>
  );
}
