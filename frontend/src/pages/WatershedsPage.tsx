/** Watershed explorer: units, upstream/downstream tracing, runoff results. */
import { useMemo, useState } from "react";
import { useApi } from "../api/useApi";
import { Async, DataTable, Empty, KV, PageHeader, Panel, Pill, Tabs, fmt } from "../components/kit";
import { type Geo, Legend, type MapLayer, MapView } from "../components/MapView";
import { useBase } from "../project/ProjectContext";

interface WsProps { name: string; code: string | null; level: string; area_km2: number; incremental_area_km2: number | null;
  is_complete: boolean; is_demo: boolean; flags: string[]; elevation_stats: Record<string, number> | null }
type WsFC = GeoJSON.FeatureCollection<GeoJSON.Geometry, WsProps>;
interface RunoffRow { id: string; kind: string; created_at: string }
interface RunoffResult { id: string; kind: string; result: { aggregate?: { area_km2: number; runoff_mm: Record<string, number> | number;
  runoff_volume_m3?: Record<string, number> | number }; warnings?: string[]; rainfall?: { season?: string; mode?: string } } }

export function WatershedsPage() {
  const base = useBase();
  const ws = useApi<WsFC>(base && `${base}/watersheds`);
  const [sel, setSel] = useState<string | null>(null);
  const [dir, setDir] = useState<"upstream" | "downstream">("downstream");
  const trace = useApi<Geo>(base && sel ? `${base}/watersheds/${sel}/${dir}` : null);
  const drains = useApi<Geo>(base && `${base}/layers/drainage-lines?limit=5000`);
  const runs = useApi<RunoffRow[]>(base && `${base}/runoff/results`);
  const [rid, setRid] = useState<string | null>(null);
  const run = useApi<RunoffResult>(base && rid ? `${base}/analysis-results/${rid}` : null);

  const feats = ws.data?.features ?? [];
  const selected = feats.find((f) => f.id === sel);
  const layers: MapLayer[] = useMemo(() => [
    { id: "ws", label: "Watersheds", kind: "fill", color: "#1d4477", data: ws.data as Geo | null, visible: true, labelProp: "name" },
    { id: "trace", label: `${dir === "upstream" ? "Upstream" : "Downstream"} of selection`, kind: "fill", color: "#0f766e",
      data: trace.data, visible: !!sel, opacity: 2 },
    { id: "drain", label: "Drainage", kind: "line", color: "#257de0", data: drains.data, visible: true },
  ], [ws.data, trace.data, drains.data, sel, dir]);

  return (
    <>
      <PageHeader title="Watershed explorer" subtitle="Delineated basins and sub-watersheds; select one to trace connected units." />
      <div className="grid gap-4 lg:grid-cols-[1fr_22rem]">
        <MapView layers={layers} height={520} onFeatureClick={(l, _p, id) => l === "ws" && id && setSel(String(id))} />
        <div className="space-y-4">
          <Panel title="Selected unit">
            {selected ? (
              <>
                <KV rows={[
                  ["Name", selected.properties.name], ["Level", selected.properties.level],
                  ["Area", `${fmt(selected.properties.area_km2, 2)} km²`],
                  ["Incremental area", selected.properties.incremental_area_km2 == null ? "—" : `${fmt(selected.properties.incremental_area_km2, 2)} km²`],
                  ["Complete", selected.properties.is_complete ? "yes" : "no (touches the data edge)"],
                  ["Data", selected.properties.is_demo ? <Pill value="demonstration" /> : "recorded"],
                ]} />
                <div className="mt-3"><Tabs value={dir} onChange={setDir} tabs={[{ key: "downstream", label: "Downstream" }, { key: "upstream", label: "Upstream" }]} /></div>
                {trace.loading ? <p className="text-sm text-slate-500">Tracing…</p> :
                  <p className="text-sm">{trace.data?.features.length ?? 0} connected unit(s) {dir}.</p>}
              </>
            ) : <Empty>Click a watershed on the map or in the table.</Empty>}
          </Panel>
          <Panel title="Legend"><Legend layers={layers} /></Panel>
        </div>
      </div>
      <Panel title="Units">
        <Async state={ws} empty={(d) => (d.features.length ? null : "No watersheds delineated yet (run delineation in M06).")}>
          {(d) => (
            <DataTable rows={d.features} rowKey={(f) => String(f.id)} selected={sel} onRowClick={(f) => setSel(String(f.id))} columns={[
              { key: "name", label: "Name", value: (f) => f.properties.name },
              { key: "level", label: "Level", value: (f) => f.properties.level },
              { key: "area", label: "Area (km²)", align: "right", value: (f) => f.properties.area_km2, render: (f) => fmt(f.properties.area_km2, 2) },
              { key: "complete", label: "Complete", value: (f) => (f.properties.is_complete ? "yes" : "no") },
            ]} />
          )}
        </Async>
      </Panel>
      <Panel title="Runoff results (M09)">
        <Async state={runs} empty={(r) => (r.length ? null : "No runoff estimates yet.")}>
          {(r) => (
            <DataTable rows={r} rowKey={(x) => x.id} selected={rid} onRowClick={(x) => setRid(x.id)} searchable={false} columns={[
              { key: "kind", label: "Type", value: (x) => x.kind.replace("runoff_", "") },
              { key: "created_at", label: "Run at", value: (x) => x.created_at.slice(0, 16).replace("T", " ") },
            ]} />
          )}
        </Async>
        {rid && (
          <div className="mt-3">
            <Async state={run}>
              {(x) => {
                const a = x.result.aggregate;
                const mm = a?.runoff_mm;
                return (
                  <div className="space-y-2 text-sm">
                    <KV rows={[["Catchment", a ? `${fmt(a.area_km2, 2)} km²` : "—"],
                      ...(typeof mm === "number" ? [["Runoff", `${fmt(mm, 1)} mm`] as [string, string]] :
                        Object.entries(mm ?? {}).map(([k, v]) => [`Runoff ${k.replaceAll("_", " ")}`, `${fmt(v, 1)} mm`] as [string, string]))]} />
                    {(x.result.warnings ?? []).map((w) => <p key={w} className="text-warn">⚠ {w}</p>)}
                    <p className="text-xs text-slate-500">Model estimate (SCS-CN). Gross runoff before losses.</p>
                  </div>
                );
              }}
            </Async>
          </div>
        )}
      </Panel>
    </>
  );
}
