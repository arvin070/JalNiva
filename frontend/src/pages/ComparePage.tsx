/** Candidate site comparison across stored screening results (M12–M21). */
import { useMemo, useState } from "react";
import { useApi } from "../api/useApi";
import { Empty, ErrorBox, Loading, Notice, PageHeader, Panel, Pill, fmt } from "../components/kit";
import { type Geo } from "../components/MapView";
import { useBase } from "../project/ProjectContext";

type Cands = Record<string, Record<string, unknown>>;
interface Latest { id: string; created_at: string; result: { candidates?: Cands; ranking?: { candidate_id: string; rank: number; score: number }[] } }

const KINDS = ["feasibility_decision", "environmental_screening", "land_analysis", "hazard_screening",
  "structure_recommendation", "water_storage", "site_ranking"] as const;

function useLatest(base: string | null, kind: string) {
  return useApi<Latest>(base && `${base}/analysis-results/latest?kind=${kind}`);
}

export function ComparePage() {
  const base = useBase();
  const sites = useApi<Geo>(base && `${base}/layers/candidate-sites?limit=5000`);
  const r = Object.fromEntries(KINDS.map((k) => [k, useLatest(base, k)])) as Record<(typeof KINDS)[number], ReturnType<typeof useLatest>>; // eslint-disable-line react-hooks/rules-of-hooks
  const [picked, setPicked] = useState<string[]>([]);
  const [q, setQ] = useState("");

  const all = useMemo(() => (sites.data?.features ?? []).map((f) => ({
    id: String(f.id), code: String(f.properties?.candidate_code ?? f.id), type: String(f.properties?.structure_type),
    score: Number(f.properties?.suitability_score ?? 0), demo: !!f.properties?.is_demo,
  })).sort((a, b) => b.score - a.score), [sites.data]);
  const screened = new Set(Object.keys(r.feasibility_decision.data?.result.candidates ?? {}));
  const options = all.filter((s) => !q || s.code.toLowerCase().includes(q.toLowerCase()));

  const item = (kind: (typeof KINDS)[number], id: string) => r[kind].data?.result.candidates?.[id] as Record<string, any> | undefined; // eslint-disable-line @typescript-eslint/no-explicit-any
  const rank = (id: string) => r.site_ranking.data?.result.ranking?.find((x) => x.candidate_id === id);
  const rows: [string, (id: string) => React.ReactNode][] = [
    ["Structure (generated as)", (id) => all.find((s) => s.id === id)?.type.replaceAll("_", " ")],
    ["Preliminary score", (id) => fmt(all.find((s) => s.id === id)?.score, 1)],
    ["Rank (M14)", (id) => { const x = rank(id); return x ? `${x.rank} (score ${fmt(x.score, 1)})` : "not ranked"; }],
    ["Feasibility (M19)", (id) => <Pill value={item("feasibility_decision", id)?.status ?? "not evaluated"} />],
    ["Unresolved issues", (id) => (item("feasibility_decision", id)?.unresolved_issues ?? []).length || "—"],
    ["Suitable structures (M12)", (id) => (item("structure_recommendation", id)?.suitable_alternatives ?? []).join(", ").replaceAll("_", " ") || "—"],
    ["Environmental risk (M16)", (id) => { const e = item("environmental_screening", id); return e ? `${fmt(e.risk_score, 2)}${e.blocking ? " · BLOCKING" : ""}` : "not screened"; }],
    ["Layers not screened", (id) => (item("environmental_screening", id)?.not_screened_categories ?? []).join(", ") || "—"],
    ["Hazard screening (M15)", (id) => <Pill value={item("hazard_screening", id)?.screening_status ?? "not screened"} />],
    ["Land status (M17)", (id) => <Pill value={item("land_analysis", id)?.land_status ?? "not analysed"} />],
    ["Land feasibility", (id) => fmt(item("land_analysis", id)?.land_feasibility, 2)],
    ["Gross storage (M21)", (id) => { const w = item("water_storage", id); return w?.storage?.gross_m3 != null ? `${fmt(w.storage.gross_m3)} m³` : "not estimated"; }],
    ["Data", (id) => all.find((s) => s.id === id)?.demo ? <Pill value="demonstration" /> : "recorded"],
  ];
  const loading = sites.loading || KINDS.some((k) => r[k].loading);

  return (
    <>
      <PageHeader title="Compare candidate sites" subtitle="Side-by-side view of the latest stored result of each analysis. Missing analyses are shown as such, not estimated." />
      <ErrorBox error={sites.error} />
      <Panel title="Choose up to four sites">
        <input type="search" placeholder="Filter by site code" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Filter sites"
          className="mb-2 w-full max-w-xs rounded-md border border-slate-300 px-2 py-1 text-sm" />
        {loading && <Loading />}
        <div className="flex max-h-48 flex-wrap gap-2 overflow-y-auto">
          {options.slice(0, 80).map((s) => {
            const on = picked.includes(s.id);
            return (
              <button key={s.id} aria-pressed={on} disabled={!on && picked.length >= 4}
                onClick={() => setPicked(on ? picked.filter((x) => x !== s.id) : [...picked, s.id])}
                className={`rounded border px-2 py-1 text-xs ${on ? "border-teal-700 bg-teal-700 text-white" : "border-slate-300 bg-white hover:bg-teal-100"} disabled:opacity-40`}>
                {s.code}{screened.has(s.id) ? " ●" : ""}
              </button>
            );
          })}
        </div>
        <p className="mt-1 text-xs text-slate-500">● = included in the latest feasibility run.</p>
      </Panel>
      {picked.length < 2 ? <Empty>Select at least two sites to compare.</Empty> : (
        <Panel title="Comparison">
          <div className="overflow-x-auto">
            <table className="min-w-full text-sm">
              <thead><tr className="bg-navy-50 text-left text-navy-800"><th className="px-3 py-2">Criterion</th>
                {picked.map((id) => <th key={id} className="px-3 py-2">{all.find((s) => s.id === id)?.code}</th>)}</tr></thead>
              <tbody>
                {rows.map(([label, f]) => (
                  <tr key={label} className="border-t border-slate-100">
                    <th scope="row" className="px-3 py-2 text-left font-medium text-slate-600">{label}</th>
                    {picked.map((id) => <td key={id} className="px-3 py-2">{f(id) ?? "—"}</td>)}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <Notice>Results come from different runs; check each run's date and inputs before deciding.</Notice>
        </Panel>
      )}
    </>
  );
}
