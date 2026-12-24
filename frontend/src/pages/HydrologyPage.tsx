import { useEffect, useState } from "react";
import { session } from "../auth/session";
import { ColumnChart, RangeChart, type Datum } from "../components/charts";
import { Card, ErrorNote } from "../components/ui";

interface Project { id: string; code: string; name: string; }
interface Station { station_id: string; first: string; last: string; days: number; completeness: number; }
interface RunoffSummary { id: string; kind: string; created_at: string; }
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/* eslint-disable @typescript-eslint/no-explicit-any */
export function HydrologyPage() {
  const [projects, setProjects] = useState<Project[]>([]);
  const [pid, setPid] = useState<string>("");
  const [stations, setStations] = useState<Station[]>([]);
  const [stats, setStats] = useState<any>(null);
  const [results, setResults] = useState<RunoffSummary[]>([]);
  const [result, setResult] = useState<any>(null);
  const [error, setError] = useState<unknown>(null);

  useEffect(() => {
    session.request<Project[]>("/projects").then((p) => {
      setProjects(p);
      if (p[0]) setPid(p[0].id);
    }).catch(setError);
  }, []);

  useEffect(() => {
    if (!pid) return;
    setStats(null); setResult(null); setError(null);
    session.request<Station[]>(`/projects/${pid}/rainfall/stations`).then((s) => {
      setStations(s);
      if (s[0]) session.request(`/projects/${pid}/rainfall/stats?station_id=${encodeURIComponent(s[0].station_id)}`)
        .then(setStats).catch(setError);
    }).catch(setError);
    session.request<RunoffSummary[]>(`/projects/${pid}/runoff/results`).then((r) => {
      setResults(r);
      if (r[0]) session.request(`/projects/${pid}/runoff/results/${r[0].id}`).then(setResult).catch(setError);
    }).catch(setError);
  }, [pid]);

  const monthly: Datum[] = stats ? MONTHS.map((m, i) => ({ label: m, value: stats.monthly_mean_mm[String(i + 1)] ?? null })) : [];
  const annual: Datum[] = stats ? stats.years.map((y: any) => ({
    label: String(y.year), value: y.complete ? y.total_mm : null,
    note: y.complete ? `${y.rainy_days} rainy days` : `incomplete (${Math.round(y.completeness * 100)}%)` })) : [];

  return (
    <>
      <Card title="Rainfall and runoff" actions={
        <select aria-label="Project" value={pid} onChange={(e) => setPid(e.target.value)}
          className="rounded-md border border-slate-300 px-2 py-1 text-sm">
          {projects.map((p) => <option key={p.id} value={p.id}>{p.code} · {p.name}</option>)}
        </select>}>
        <ErrorNote error={error} />
        {stations.length === 0 && <p className="text-sm text-slate-500">No rainfall imported for this project.</p>}
        {stats && (
          <div className="space-y-6">
            <p className="text-sm text-slate-600">
              Station <strong>{stats.station_id}</strong>, {stats.period[0]} to {stats.period[1]}.
              Mean annual rainfall {stats.annual.mean ?? "–"} mm over {stats.annual.n} complete years.
            </p>
            <ColumnChart title="Mean monthly rainfall (complete months only)" unit="mm" data={monthly} />
            <ColumnChart title="Annual rainfall (incomplete years shown as no data)" unit="mm" data={annual} />
          </div>
        )}
      </Card>

      {result && (
        <Card title={`Runoff estimate · ${result.kind}`} actions={
          <select aria-label="Runoff result" value={result.id}
            onChange={(e) => session.request(`/projects/${pid}/runoff/results/${e.target.value}`).then(setResult)}
            className="rounded-md border border-slate-300 px-2 py-1 text-sm">
            {results.map((r) => <option key={r.id} value={r.id}>{new Date(r.created_at).toLocaleString()} · {r.kind}</option>)}
          </select>}>
          <p className="mb-3 rounded bg-amber-50 p-2 text-xs text-amber-900">{result.disclaimer}</p>
          <table className="mb-4 w-full text-left text-sm">
            <thead className="text-slate-500"><tr><th>Watershed</th><th>Area km²</th><th>Runoff</th><th>Volume m³</th></tr></thead>
            <tbody>
              {[...result.watersheds, { ...result.aggregate, name: "All selected (no double counting)" }].map((w: any) => (
                <tr key={w.name} className="border-t border-slate-100">
                  <td className="py-1">{w.name}</td><td>{w.area_km2}</td>
                  <td>{typeof w.runoff_mm === "number" ? `${w.runoff_mm} mm` : `median ${w.runoff_mm.median} mm`}</td>
                  <td>{typeof w.runoff_volume_m3 === "number" ? w.runoff_volume_m3.toLocaleString()
                    : `median ${w.runoff_volume_m3.median.toLocaleString()} · 75% dependable ${w.runoff_volume_m3.dependable_75pct.toLocaleString()}`}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {result.mode === "event" ? (
            <div className="space-y-6">
              <ColumnChart title="Runoff by land use and soil group" unit="mm"
                data={result.charts.runoff_by_component.map((c: any) => ({
                  label: `${c.land_use.replaceAll("_", " ")} (${c.hsg})`, value: c.runoff_mm,
                  note: `CN ${c.cn_used}, ${Math.round(c.fraction * 100)}% of area` }))} />
              {result.charts.sensitivity_tornado.length > 0 && (
                <RangeChart title="Sensitivity of runoff depth" unit="mm" baseLabel="base"
                  base={result.charts.sensitivity_tornado[0].base_mm}
                  data={result.charts.sensitivity_tornado.map((s: any) => ({ label: s.parameter, low: s.low_mm, high: s.high_mm }))} />
              )}
            </div>
          ) : (
            <ColumnChart title="Seasonal runoff by year" unit="mm"
              data={result.charts.seasonal_runoff_by_year.map((y: any) => ({
                label: String(y.year), value: y.runoff_mm, note: `rainfall ${y.rainfall_mm} mm` }))} />
          )}
        </Card>
      )}
    </>
  );
}
