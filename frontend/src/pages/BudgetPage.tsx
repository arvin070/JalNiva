/** Budget optimisation dashboard (M27): runs, the three portfolios, reasons, new runs. */
import { useState } from "react";
import { post, useApi } from "../api/useApi";
import { can } from "../auth/access";
import { useAuth } from "../auth/AuthContext";
import { Async, Btn, DataTable, Empty, ErrorBox, Input, Notice, PageHeader, Panel, Pill, fmt, inr } from "../components/kit";
import { useBase } from "../project/ProjectContext";

/* eslint-disable @typescript-eslint/no-explicit-any */
interface RunRow { id: string; created_at: string; budget: { value: number; source: string }; label: string }
const NAMES: Record<string, string> = { maximum_benefit: "Maximum benefit", minimum_cost: "Minimum cost", balanced: "Balanced" };

export function BudgetPage() {
  const base = useBase();
  const { me, membership } = useAuth();
  const runs = useApi<RunRow[]>(base && `${base}/portfolio/runs`);
  const [sel, setSel] = useState<string | null>(null);
  const rid = sel ?? runs.data?.[runs.data.length - 1]?.id ?? null;
  const run = useApi<any>(base && rid ? `${base}/portfolio/runs/${rid}` : null);
  const [budget, setBudget] = useState("");
  const [source, setSource] = useState("");
  const [allowDemo, setAllowDemo] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<unknown>(null);
  const mayRun = can(me, membership, "project:update");

  const start = async () => {
    setBusy(true); setErr(null);
    try {
      const r = await post<{ id: string }>(`${base}/portfolio/optimize`, {
        budget: { value: Number(budget), source }, allow_demonstration_costs: allowDemo });
      runs.reload(); setSel(r.id);
    } catch (e) { setErr(e); } finally { setBusy(false); }
  };

  return (
    <>
      <PageHeader title="Budget optimisation" subtitle="Portfolio alternatives from the OR-Tools model (M27). Decision support only: officers decide." />
      <div className="grid gap-4 lg:grid-cols-[1fr_22rem]">
        <Panel title="Runs">
          <Async state={runs} empty={(r) => (r.length ? null : "No optimisation has been run yet.")}>
            {(r) => (
              <DataTable rows={[...r].reverse()} rowKey={(x) => x.id} selected={rid} onRowClick={(x) => setSel(x.id)} searchable={false} columns={[
                { key: "created_at", label: "Run at", value: (x) => x.created_at.slice(0, 16).replace("T", " ") },
                { key: "budget", label: "Budget", align: "right", value: (x) => x.budget?.value, render: (x) => inr(x.budget?.value) },
                { key: "source", label: "Budget source", value: (x) => x.budget?.source },
              ]} />
            )}
          </Async>
        </Panel>
        <Panel title="New run">
          {!mayRun ? <Notice>Your role cannot run optimisations.</Notice> : (
            <div className="space-y-2">
              <Input label="Available budget (₹)" type="number" min={1} value={budget} onChange={(e) => setBudget(e.target.value)} />
              <Input label="Budget source (order / allocation reference)" value={source} onChange={(e) => setSource(e.target.value)} />
              <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={allowDemo} onChange={(e) => setAllowDemo(e.target.checked)} />
                Allow DEMONSTRATION costs (illustration only)</label>
              <ErrorBox error={err} />
              <Btn disabled={busy || !budget || source.length < 3} onClick={start}>{busy ? "Optimising…" : "Run optimisation"}</Btn>
              <p className="text-xs text-slate-500">Uses the default objectives and constraints. Villages, priorities and must-include sites can be set through the API.</p>
            </div>
          )}
        </Panel>
      </div>
      {rid && (
        <Async state={run}>
          {(r) => {
            const ports = Object.entries(r.portfolios ?? {}) as [string, any][];
            const total = r.budget?.value ?? 0;
            return (
              <>
                <Notice tone="warn">{r.label}: {r.notice}</Notice>
                {r.error && <Notice tone="critical">{r.error}</Notice>}
                {ports.length === 0 ? <Empty>No portfolio could be formed; see the alternatives and their exclusion reasons below.</Empty> : (
                  <div className="grid gap-4 md:grid-cols-3">
                    {ports.map(([k, p]) => {
                      const used = total ? Math.min(1, (p.total_cost ?? 0) / total) : 0;
                      return (
                        <Panel key={k} title={NAMES[k] ?? k}>
                          <div className="space-y-2 text-sm">
                            <div><Pill value={p.solver_status ?? p.status} /></div>
                            <div className="flex justify-between"><span>Sites</span><strong>{p.sites}</strong></div>
                            <div className="flex justify-between"><span>Capital cost</span><strong>{inr(p.total_cost)}</strong></div>
                            <div aria-label={`Budget used ${fmt(used * 100)}%`}>
                              <div className="h-2 rounded bg-navy-100"><div className="h-2 rounded bg-teal-700" style={{ width: `${used * 100}%` }} /></div>
                              <div className="mt-0.5 text-xs text-slate-500">{fmt(used * 100, 1)}% of budget · remaining {inr(p.remaining_budget)}</div>
                            </div>
                            <div className="flex justify-between"><span>Water conserved</span><strong>{fmt(p.water_conserved_m3)} m³</strong></div>
                            <div className="flex justify-between"><span>Cost per m³ (lifecycle)</span><strong>{fmt(p.lifecycle_cost_per_m3, 2)}</strong></div>
                            <div className="flex justify-between"><span>Households covered</span><strong>{fmt(p.households_covered)}</strong></div>
                            <div className="flex justify-between"><span>Shared runoff deducted</span><strong>{fmt(p.shared_runoff_deduction_m3)} m³</strong></div>
                            <details><summary className="cursor-pointer text-teal-800">Reasons</summary>
                              <ul className="mt-1 list-disc pl-5 text-xs">
                                {(p.decisions?.selected ?? []).map((d: any) => <li key={d.id}><strong>Selected</strong> {d.label}: {d.reasons.join("; ")}</li>)}
                                {(p.decisions?.rejected ?? []).map((d: any) => <li key={d.id}><strong>Not selected</strong> {d.label}: {d.reasons.join("; ")}</li>)}
                              </ul>
                            </details>
                          </div>
                        </Panel>
                      );
                    })}
                  </div>
                )}
                <Panel title="Alternatives considered">
                  <DataTable rows={r.alternatives ?? []} rowKey={(a: any) => a.id} columns={[
                    { key: "label", label: "Alternative" },
                    { key: "eligible", label: "Eligible", render: (a: any) => <Pill value={a.eligible ? "eligible" : "excluded"} /> },
                    { key: "cost", label: "Cost", align: "right", value: (a: any) => a.cost, render: (a: any) => inr(a.cost) },
                    { key: "benefit_m3", label: "Benefit (m³)", align: "right", value: (a: any) => a.benefit_m3, render: (a: any) => fmt(a.benefit_m3) },
                    { key: "why", label: "Excluded because / flags", value: (a: any) => [...(a.excluded_because ?? []), ...(a.flags ?? [])].join("; ") || "—" },
                  ]} />
                </Panel>
              </>
            );
          }}
        </Async>
      )}
    </>
  );
}
