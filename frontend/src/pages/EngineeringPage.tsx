/** Engineering workspace: conceptual designs, BOQ, cost estimates and execution plans. */
import { useState } from "react";
import { useApi } from "../api/useApi";
import { Async, AuthImage, DataTable, Empty, KV, Notice, PageHeader, Panel, Pill, Tabs, fmt, inr } from "../components/kit";
import { useBase } from "../project/ProjectContext";

/* eslint-disable @typescript-eslint/no-explicit-any */
interface DesignRow { id: string; title: string; structure_type: string; status: string; revision: number }
interface BoqRow { id: string; title: string; status: string; revision: number; design_record_id: string; stale: boolean }
interface EstRow { id: string; title: string; status: string; boq_document_id: string; label?: string; capital?: { low: number; expected: number; high: number } }
interface PlanRow { id: string; design_record_id: string; title: string; revision: number; finish_date: string; complete: boolean; stale: string[] }

type Tab = "design" | "boq" | "cost" | "schedule";

export function EngineeringPage() {
  const base = useBase();
  const designs = useApi<DesignRow[]>(base && `${base}/designs`);
  const [sel, setSel] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>("design");
  const did = sel ?? designs.data?.[0]?.id ?? null;
  const design = useApi<any>(base && did ? `${base}/designs/${did}` : null);
  const boqs = useApi<BoqRow[]>(base && `${base}/boq`);
  const boq = boqs.data?.find((b) => b.design_record_id === did);
  const boqDoc = useApi<any>(base && boq ? `${base}/boq/${boq.id}` : null);
  const ests = useApi<EstRow[]>(base && `${base}/cost-estimates`);
  const est = ests.data?.find((e) => e.boq_document_id === boq?.id);
  const plans = useApi<PlanRow[]>(base && `${base}/execution-plans`);
  const planRow = plans.data?.find((x) => x.design_record_id === did);
  const plan = useApi<any>(base && planRow ? `${base}/execution-plans/${planRow.id}` : null);

  return (
    <>
      <PageHeader title="Engineering workspace" subtitle="Conceptual designs and their quantities, costs and schedules. Designs are conceptual; safety must be certified by a qualified engineer." />
      <Panel title="Designs">
        <Async state={designs} empty={(d) => (d.length ? null : "No designs yet. Create one from a candidate site (M20).")}>
          {(d) => (
            <DataTable rows={d} rowKey={(r) => r.id} selected={did} onRowClick={(r) => setSel(r.id)} columns={[
              { key: "title", label: "Design" },
              { key: "structure_type", label: "Structure", value: (r) => r.structure_type.replaceAll("_", " ") },
              { key: "status", label: "Status", render: (r) => <Pill value={r.status} /> },
              { key: "revision", label: "Rev.", align: "right" },
            ]} />
          )}
        </Async>
      </Panel>
      {did && (
        <Panel>
          <Tabs value={tab} onChange={setTab} tabs={[{ key: "design", label: "Design" }, { key: "boq", label: "BOQ" },
            { key: "cost", label: "Cost estimate" }, { key: "schedule", label: "Execution schedule" }]} />
          {tab === "design" && (
            <Async state={design}>
              {(d) => (
                <div className="grid gap-4 lg:grid-cols-2">
                  <div className="space-y-3">
                    <KV rows={[["Status", <Pill value={d.status} />], ["Template", `${d.template_version}${d.template_status ? ` (${d.template_status})` : ""}`],
                      ["Revision", d.revision], ["Required inputs", d.completeness ? `${d.completeness.required_provided}${d.completeness.complete ? " — complete" : ""}` : "—"],
                      ["Missing", (d.completeness?.missing_required ?? []).join(", ") || "none"]]} />
                    {(d.consistency_errors ?? []).map((e: string) => <Notice key={e} tone="critical">{e}</Notice>)}
                    <h3 className="font-medium text-navy-900">Inputs</h3>
                    <DataTable searchable={false} rows={Object.entries(d.inputs ?? {}).filter(([, v]: any) => typeof v?.value !== "object")}
                      rowKey={([k]) => k} columns={[
                        { key: "k", label: "Input", value: ([k]) => k.replaceAll("_", " ") },
                        { key: "v", label: "Value", value: ([, v]: any) => `${v?.value ?? "—"} ${v?.unit ?? ""}` },
                        { key: "s", label: "Source", value: ([, v]: any) => v?.source ?? "—" },
                      ]} />
                    <h3 className="font-medium text-navy-900">Derived (calculated)</h3>
                    <DataTable searchable={false} rows={Object.entries(d.derived ?? {})} rowKey={([k]) => k} columns={[
                      { key: "k", label: "Quantity", value: ([k]) => k.replaceAll("_", " ") },
                      { key: "v", label: "Value", value: ([, v]: any) => v?.status === "computed" ? `${fmt(v.value, 3)} ${v.unit ?? ""}` : (v?.status ?? "—") },
                    ]} />
                  </div>
                  <div>
                    {d.has_drawing ? <AuthImage path={`${base}/designs/${did}/drawing.svg`} alt={`Conceptual drawing of ${d.title}`} className="rounded border" />
                      : <Empty>No drawing for this design.</Empty>}
                    <p className="mt-2 text-xs text-slate-500">{d.notice}</p>
                  </div>
                </div>
              )}
            </Async>
          )}
          {tab === "boq" && (!boq ? <Empty>No BOQ for this design (M25).</Empty> : (
            <Async state={boqDoc}>
              {(b) => (
                <div className="space-y-2">
                  <p className="text-sm"><Pill value={b.status} /> revision {b.revision}{b.stale ? " · stale (design changed)" : ""}</p>
                  <DataTable rows={b.items} rowKey={(i: any) => i.code} columns={[
                    { key: "code", label: "Code" }, { key: "description", label: "Item" }, { key: "unit", label: "Unit" },
                    { key: "quantity", label: "Quantity", align: "right", render: (i: any) => i.quantity == null ? "missing" : fmt(i.quantity, 2) },
                    { key: "status", label: "Status", render: (i: any) => <Pill value={i.status} /> },
                    { key: "source", label: "Basis", value: (i: any) => i.formula ?? i.source },
                  ]} />
                </div>
              )}
            </Async>
          ))}
          {tab === "cost" && (!est ? <Empty>No cost estimate for this BOQ (M26).</Empty> : (
            <div className="space-y-3">
              {est.label?.includes("DEMONSTRATION") && <Notice tone="warn">{est.label}</Notice>}
              <KV rows={[["Status", <Pill value={est.status} />], ["Capital (low / expected / high)",
                est.capital ? `${inr(est.capital.low)} / ${inr(est.capital.expected)} / ${inr(est.capital.high)}` : "—"]]} />
              <div className="grid gap-4 lg:grid-cols-2">
                <AuthImage path={`${base}/cost-estimates/${est.id}/charts/breakdown.svg`} alt="Cost breakdown chart" />
                <AuthImage path={`${base}/cost-estimates/${est.id}/charts/lifecycle.svg`} alt="Lifecycle cost chart" />
              </div>
            </div>
          ))}
          {tab === "schedule" && (!plan.data && !plan.loading ? <Empty>No execution plan for this design (M28).</Empty> : (
            <Async state={plan}>
              {(p) => (
                <div className="space-y-3">
                  <KV rows={[["Start", p.start_date], ["Estimated finish", p.plan?.finish_date ?? p.result?.finish_date],
                    ["Critical path", (p.plan?.critical_path ?? p.result?.critical_path ?? []).join(" → ")],
                    ["Readiness", p.readiness ? `${Object.values(p.readiness.tasks ?? {}).filter((t: any) => t.status === "ready_to_start").length} task(s) ready to start` : "—"]]} />
                  <div className="overflow-x-auto"><AuthImage path={`${base}/execution-plans/${p.id}/gantt.svg`} alt="Gantt chart with critical path" /></div>
                </div>
              )}
            </Async>
          ))}
        </Panel>
      )}
    </>
  );
}
