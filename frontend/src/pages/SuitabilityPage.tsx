/** Site suitability heatmap: density of candidates weighted by their preliminary score. */
import { useMemo, useState } from "react";
import { useApi } from "../api/useApi";
import { Async, DataTable, Notice, PageHeader, Panel, Pill, Select, fmt } from "../components/kit";
import { type Geo, Legend, type MapLayer, MapView, STRUCTURE_COLORS } from "../components/MapView";
import { useBase } from "../project/ProjectContext";

interface Rank { candidate_id: string; candidate_code: string; structure_type: string; rank: number; score: number;
  max_rank_shift_in_sensitivity?: number; evidence_completeness?: number }
interface Latest<R> { id: string; created_at: string; result: R; warnings: string[] }
interface Mcda { ranking: Rank[]; excluded: { candidate_code: string; reasons: string[] }[]; warnings: string[]; criteria_used: { criterion: string; weight: number }[] }

export function SuitabilityPage() {
  const base = useBase();
  const sites = useApi<Geo>(base && `${base}/layers/candidate-sites?limit=5000`);
  const mcda = useApi<Latest<Mcda>>(base && `${base}/analysis-results/latest?kind=mcda`);
  const [type, setType] = useState("all");
  const [minScore, setMinScore] = useState(0);
  const [points, setPoints] = useState(true);

  const filtered: Geo | null = useMemo(() => sites.data ? {
    type: "FeatureCollection",
    features: sites.data.features.filter((f) => (type === "all" || f.properties?.structure_type === type)
      && Number(f.properties?.suitability_score ?? 0) >= minScore),
  } : null, [sites.data, type, minScore]);
  const types = [...new Set((sites.data?.features ?? []).map((f) => String(f.properties?.structure_type)))].sort();
  const layers: MapLayer[] = [
    { id: "heat", label: "Suitability density (score-weighted)", kind: "heatmap", color: "#14b8a6", data: filtered, visible: true, weightProp: "suitability_score", opacity: 0.85 },
    { id: "pts", label: "Candidate sites", kind: "point", color: "#257de0", data: filtered, visible: points, weightProp: "suitability_score",
      labelProp: "candidate_code", colorMatch: { prop: "structure_type", colors: STRUCTURE_COLORS } },
  ];

  return (
    <>
      <PageHeader title="Site suitability heatmap" subtitle="Preliminary suitability indicator from candidate generation (M11), with the stored MCDA ranking (M13)." />
      <Notice tone="warn">Scores are screening indicators from modelled layers. They are not a site approval; every site still needs field verification.</Notice>
      <Panel>
        <div className="flex flex-wrap items-end gap-4">
          <Select label="Structure type" value={type} onChange={setType}
            options={[{ value: "all", label: "All types" }, ...types.map((t) => ({ value: t, label: t.replaceAll("_", " ") }))]} />
          <label className="text-sm">
            <span className="mb-1 block font-medium text-slate-700">Minimum score: {minScore}</span>
            <input type="range" min={0} max={100} step={5} value={minScore} onChange={(e) => setMinScore(Number(e.target.value))} aria-label="Minimum score" />
          </label>
          <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={points} onChange={(e) => setPoints(e.target.checked)} /> Show site points</label>
          <span className="text-sm text-slate-600">{filtered?.features.length ?? 0} of {sites.data?.features.length ?? 0} sites shown</span>
        </div>
      </Panel>
      <div className="grid gap-4 lg:grid-cols-[1fr_18rem]">
        <Async state={sites} empty={(d) => (d.features.length ? null : "No candidate sites yet (run candidate generation).")}>
          {() => <MapView layers={layers} height={540} />}
        </Async>
        <Panel title="Legend"><Legend layers={layers} /></Panel>
      </div>
      <Panel title="MCDA ranking (latest run)">
        <Async state={mcda}>
          {(m) => (
            <div className="space-y-3">
              <p className="text-xs text-slate-500">Run {m.created_at.slice(0, 16).replace("T", " ")} · criteria: {m.result.criteria_used.map((c) => `${c.criterion.replaceAll("_", " ")} (${fmt(c.weight * 100)}%)`).join(", ")}</p>
              {m.result.warnings.map((w) => <p key={w} className="text-sm text-warn">⚠ {w}</p>)}
              <DataTable rows={m.result.ranking} rowKey={(r) => r.candidate_id} columns={[
                { key: "rank", label: "Rank", align: "right" },
                { key: "candidate_code", label: "Site" },
                { key: "structure_type", label: "Structure", value: (r) => r.structure_type.replaceAll("_", " ") },
                { key: "score", label: "Score", align: "right", render: (r) => fmt(r.score, 1) },
                { key: "shift", label: "Rank shift in sensitivity", align: "right", value: (r) => r.max_rank_shift_in_sensitivity ?? null },
              ]} />
              {m.result.excluded.length > 0 && (
                <details className="text-sm"><summary className="cursor-pointer">Excluded sites ({m.result.excluded.length})</summary>
                  <ul className="mt-1 list-disc pl-5">{m.result.excluded.map((e) => <li key={e.candidate_code}>{e.candidate_code}: {e.reasons.join("; ")}</li>)}</ul>
                </details>
              )}
            </div>
          )}
        </Async>
        {mcda.error ? <p className="mt-2 text-xs text-slate-500">No MCDA run yet: run it from the analysis API (M13).</p> : null}
        <div className="mt-2"><Pill value="provisional" /> <span className="text-xs text-slate-500">Weights are provisional defaults unless a reviewed rule set is used.</span></div>
      </Panel>
    </>
  );
}
