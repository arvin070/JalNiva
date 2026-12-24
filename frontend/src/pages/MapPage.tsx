/** Interactive GIS map with layer management (visibility, opacity, per-layer status). */
import { useEffect, useMemo, useState } from "react";
import { session } from "../auth/session";
import { useApi } from "../api/useApi";
import { Async, DataTable, ErrorBox, KV, PageHeader, Panel, Pill } from "../components/kit";
import { type Geo, Legend, type MapLayer, MapView, STRUCTURE_COLORS } from "../components/MapView";
import { useBase } from "../project/ProjectContext";

interface LayerInfo { name: string; geometry_type: string; count: number; writable: boolean }
interface Dataset { id: string; name: string; kind: string; source_name: string; is_demo: boolean; license: string | null;
  versions?: { id: string; version: number; created_at: string }[] }

const STYLE: Record<string, { color: string; kind: MapLayer["kind"]; label: string }> = {
  watersheds: { color: "#1d4477", kind: "fill", label: "Watersheds" },
  "drainage-lines": { color: "#257de0", kind: "line", label: "Drainage lines" },
  "land-parcels": { color: "#8a5a00", kind: "fill", label: "Land parcels (restricted)" },
  "hazard-zones": { color: "#b42318", kind: "fill", label: "Hazard zones" },
  "candidate-sites": { color: "#257de0", kind: "point", label: "Candidate sites" },
  structures: { color: "#0b2545", kind: "point", label: "Structures" },
  surveys: { color: "#0f766e", kind: "point", label: "Field surveys" },
  "terrain-products": { color: "#666666", kind: "line", label: "Terrain product footprints" },
};

export function MapPage() {
  const base = useBase();
  const list = useApi<LayerInfo[]>(base && `${base}/layers`);
  const datasets = useApi<Dataset[]>(base && `/datasets?project_id=${base.split("/")[2]}`);
  const [on, setOn] = useState<Record<string, boolean>>({ "candidate-sites": true, watersheds: true, "drainage-lines": true, surveys: true });
  const [opacity, setOpacity] = useState<Record<string, number>>({});
  const [data, setData] = useState<Record<string, Geo | null>>({});
  const [errors, setErrors] = useState<Record<string, unknown>>({});
  const [picked, setPicked] = useState<{ layer: string; props: Record<string, unknown> } | null>(null);

  useEffect(() => { setData({}); setErrors({}); setPicked(null); }, [base]);

  useEffect(() => {
    if (!base || !list.data) return;
    for (const l of list.data) {
      if (!on[l.name] || data[l.name] !== undefined || l.count === 0) continue;
      setData((d) => ({ ...d, [l.name]: null }));
      session.request<Geo>(`${base}/layers/${l.name}?limit=5000`)
        .then((g) => setData((d) => ({ ...d, [l.name]: g })))
        .catch((e) => setErrors((x) => ({ ...x, [l.name]: e })));
    }
  }, [base, list.data, on, data]);

  const layers: MapLayer[] = useMemo(() => (list.data ?? []).filter((l) => STYLE[l.name]).map((l) => ({
    id: l.name, label: STYLE[l.name].label, kind: STYLE[l.name].kind, color: STYLE[l.name].color,
    data: data[l.name] ?? null, visible: !!on[l.name] && !errors[l.name], opacity: opacity[l.name] ?? 1,
    labelProp: l.name === "candidate-sites" ? "candidate_code" : "name",
    weightProp: l.name === "candidate-sites" ? "suitability_score" : undefined,
    colorMatch: l.name === "candidate-sites" ? { prop: "structure_type", colors: STRUCTURE_COLORS } : undefined,
  })), [list.data, data, on, opacity, errors]);

  return (
    <>
      <PageHeader title="GIS map & layers" subtitle="Project layers from the spatial database (EPSG:4326). Point size shows the preliminary suitability indicator." />
      <div className="grid gap-4 lg:grid-cols-[1fr_20rem]">
        <div className="space-y-3">
          <MapView layers={layers} height={600} onFeatureClick={(layer, props) => setPicked({ layer, props })} />
          {picked && (
            <Panel title={`Selected: ${String(picked.props.candidate_code ?? picked.props.name ?? picked.layer)}`}
              actions={<button className="text-sm underline" onClick={() => setPicked(null)}>Close</button>}>
              <KV rows={Object.entries(picked.props).filter(([, v]) => typeof v !== "object" || v === null)
                .slice(0, 16).map(([k, v]) => [k.replaceAll("_", " "), String(v ?? "—")])} />
            </Panel>
          )}
        </div>
        <div className="space-y-4">
          <Panel title="Layers">
            <Async state={list} empty={(l) => (l.length ? null : "No layers.")}>
              {(ls) => (
                <ul className="space-y-3">
                  {ls.filter((l) => STYLE[l.name]).map((l) => (
                    <li key={l.name} className="text-sm">
                      <label className="flex items-center gap-2">
                        <input type="checkbox" checked={!!on[l.name]} disabled={l.count === 0}
                          onChange={(e) => setOn({ ...on, [l.name]: e.target.checked })} />
                        <span className="font-medium">{STYLE[l.name].label}</span>
                        <span className="ml-auto text-xs text-slate-500">{l.count} features</span>
                      </label>
                      {on[l.name] && l.count > 0 && (
                        <label className="ml-6 flex items-center gap-2 text-xs text-slate-600">
                          Opacity
                          <input type="range" min={0.1} max={1} step={0.1} value={opacity[l.name] ?? 1}
                            onChange={(e) => setOpacity({ ...opacity, [l.name]: Number(e.target.value) })} aria-label={`${l.name} opacity`} />
                        </label>
                      )}
                      {on[l.name] && data[l.name] === null && !errors[l.name] && <div className="ml-6 text-xs text-slate-500">Loading…</div>}
                      {errors[l.name] ? <div className="ml-6 mt-1"><ErrorBox error={errors[l.name]} /></div> : null}
                    </li>
                  ))}
                </ul>
              )}
            </Async>
          </Panel>
          <Panel title="Legend"><Legend layers={layers} /></Panel>
        </div>
      </div>
      <Panel title="Datasets used by this project">
        <Async state={datasets} empty={(d) => (d.length ? null : "No datasets registered.")}>
          {(d) => (
            <DataTable rows={d} rowKey={(x) => x.id} columns={[
              { key: "name", label: "Dataset" }, { key: "kind", label: "Kind" },
              { key: "source_name", label: "Source" }, { key: "license", label: "Licence", value: (x) => x.license ?? "—" },
              { key: "versions", label: "Versions", value: (x) => x.versions?.length ?? 0, align: "right" },
              { key: "is_demo", label: "Data status", render: (x) => x.is_demo ? <Pill value="demonstration" /> : <Pill value="recorded" /> },
            ]} />
          )}
        </Async>
      </Panel>
    </>
  );
}
