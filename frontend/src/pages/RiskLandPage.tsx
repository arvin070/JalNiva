/** Risk and land ownership dashboard (M15 hazards, M16 environment, M17 land). */
import { useMemo } from "react";
import { useApi } from "../api/useApi";
import { Async, DataTable, ErrorBox, Notice, PageHeader, Panel, Pill, Stat, fmt } from "../components/kit";
import { type Geo } from "../components/MapView";
import { useBase } from "../project/ProjectContext";

/* eslint-disable @typescript-eslint/no-explicit-any */
interface Latest { id: string; created_at: string; result: { candidates?: Record<string, any>; disclaimer?: string; note?: string } }

export function RiskLandPage() {
  const base = useBase();
  const env = useApi<Latest>(base && `${base}/analysis-results/latest?kind=environmental_screening`);
  const haz = useApi<Latest>(base && `${base}/analysis-results/latest?kind=hazard_screening`);
  const land = useApi<Latest>(base && `${base}/analysis-results/latest?kind=land_analysis`);
  const parcels = useApi<Geo>(base && `${base}/land/parcels`);

  const ids = useMemo(() => [...new Set([...Object.keys(env.data?.result.candidates ?? {}),
    ...Object.keys(haz.data?.result.candidates ?? {}), ...Object.keys(land.data?.result.candidates ?? {})])], [env.data, haz.data, land.data]);
  const rows = ids.map((id) => {
    const e = env.data?.result.candidates?.[id], h = haz.data?.result.candidates?.[id], l = land.data?.result.candidates?.[id];
    return { id, code: e?.candidate_code ?? h?.candidate_code ?? l?.candidate_code ?? id.slice(0, 8),
      type: e?.structure_type ?? h?.structure_type ?? l?.structure_type, risk: e?.risk_score as number | undefined,
      blocking: e?.blocking as boolean | undefined, notScreened: (e?.not_screened_categories ?? []) as string[],
      hazard: h?.screening_status as string | undefined, unresolved: (h?.unresolved_hazards ?? []) as unknown[],
      landStatus: l?.land_status as string | undefined, landFeas: l?.land_feasibility as number | undefined,
      flags: (l?.acquisition_risk_flags ?? []) as string[] };
  });
  const by = (f: (r: (typeof rows)[number]) => string | undefined) => rows.reduce<Record<string, number>>((m, r) => {
    const k = f(r) ?? "not analysed"; m[k] = (m[k] ?? 0) + 1; return m; }, {});
  const landCounts = by((r) => r.landStatus);
  const hazCounts = by((r) => r.hazard);

  return (
    <>
      <PageHeader title="Risk and land ownership" subtitle="Latest screening results per candidate. Screening flags issues for review; it does not grant or refuse clearance." />
      <ErrorBox error={env.error && haz.error && land.error ? env.error : null} />
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Stat label="Sites screened" value={fmt(rows.length)} />
        <Stat label="Blocking environmental constraint" value={fmt(rows.filter((r) => r.blocking).length)} note="M16" />
        <Stat label="High hazard identified" value={fmt(hazCounts["high_hazard_identified"] ?? 0)} note="M15" />
        <Stat label="Private or mixed land" value={fmt((landCounts["private"] ?? 0) + (landCounts["mixed"] ?? 0))} note="M17" />
      </div>
      <div className="grid gap-4 md:grid-cols-2">
        <Panel title="Land status">
          <ul className="space-y-1 text-sm">{Object.entries(landCounts).map(([k, v]) => <li key={k} className="flex justify-between"><Pill value={k} /><span>{v}</span></li>)}</ul>
        </Panel>
        <Panel title="Hazard screening status">
          <ul className="space-y-1 text-sm">{Object.entries(hazCounts).map(([k, v]) => <li key={k} className="flex justify-between"><Pill value={k} /><span>{v}</span></li>)}</ul>
        </Panel>
      </div>
      <Panel title="Sites">
        {rows.length === 0 ? <Notice>No screening has been run yet (M15–M17).</Notice> : (
          <DataTable rows={rows} rowKey={(r) => r.id} columns={[
            { key: "code", label: "Site" },
            { key: "type", label: "Structure", value: (r) => (r.type ?? "—").replaceAll("_", " ") },
            { key: "risk", label: "Env. risk", align: "right", value: (r) => r.risk ?? null, render: (r) => r.risk == null ? "not screened" : fmt(r.risk, 2) },
            { key: "blocking", label: "Blocking", value: (r) => (r.blocking == null ? "—" : r.blocking ? "yes" : "no"),
              render: (r) => r.blocking == null ? "—" : r.blocking ? <Pill value="blocking" /> : "no" },
            { key: "notScreened", label: "Layers not screened", value: (r) => r.notScreened.join(", ") || "—" },
            { key: "hazard", label: "Hazard", value: (r) => r.hazard, render: (r) => <Pill value={r.hazard ?? "not screened"} /> },
            { key: "landStatus", label: "Land", value: (r) => r.landStatus, render: (r) => <Pill value={r.landStatus ?? "not analysed"} /> },
            { key: "landFeas", label: "Land feasibility", align: "right", value: (r) => r.landFeas ?? null, render: (r) => fmt(r.landFeas, 2) },
            { key: "flags", label: "Acquisition flags", value: (r) => r.flags.join("; ") || "—" },
          ]} />
        )}
        {env.data?.result.disclaimer && <p className="mt-2 text-xs text-slate-500">{env.data.result.disclaimer}</p>}
      </Panel>
      <Panel title="Land parcels">
        <Async state={parcels} empty={(p) => (p.features.length ? null : "No land parcels loaded. Ownership cannot be assessed without the parcel layer.")}>
          {(p) => (
            <DataTable rows={p.features} rowKey={(f) => String(f.id)} columns={[
              { key: "survey_number", label: "Survey no.", value: (f) => f.properties?.survey_number },
              { key: "village", label: "Village", value: (f) => f.properties?.village },
              { key: "ownership_type", label: "Ownership", value: (f) => f.properties?.ownership_type },
              { key: "verified", label: "Verified", value: (f) => (f.properties?.ownership_verified ? "yes" : "no") },
            ]} />
          )}
        </Async>
      </Panel>
    </>
  );
}
