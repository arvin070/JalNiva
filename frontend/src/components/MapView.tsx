/**
 * MapLibre GL map for project GeoJSON layers.
 *
 * Basemap: OpenStreetMap raster tiles by default (attribution shown), overridable with
 * VITE_BASEMAP_TILES, and switchable off for offline use. Project data always comes from
 * the JALNIVA API, never from the basemap.
 */
import maplibregl, { type GeoJSONSource, type MapGeoJSONFeature } from "maplibre-gl";
import { useEffect, useRef, useState } from "react";

export type Geo = GeoJSON.FeatureCollection;

export interface MapLayer {
  id: string;
  label: string;
  data: Geo | null;
  kind: "point" | "line" | "fill" | "heatmap";
  color: string;
  visible: boolean;
  opacity?: number;
  /** numeric property → circle radius / heat weight (0–100 scale expected) */
  weightProp?: string;
  /** property → colour match (categorical) */
  colorMatch?: { prop: string; colors: Record<string, string> };
  labelProp?: string;
}

// Keep MapLibre's worker pool alive across map instances (a map removed while its style is
// still loading, e.g. React's development double-mount, otherwise stalls the next one).
maplibregl.prewarm();

const TILES = (import.meta.env.VITE_BASEMAP_TILES as string | undefined)
  ?? "https://tile.openstreetmap.org/{z}/{x}/{y}.png";

function bboxOf(layers: MapLayer[]): [number, number, number, number] | null {
  let b: [number, number, number, number] | null = null;
  const visit = (c: unknown): void => {
    if (Array.isArray(c) && typeof c[0] === "number") {
      const [x, y] = c as number[];
      b = b ? [Math.min(b[0], x), Math.min(b[1], y), Math.max(b[2], x), Math.max(b[3], y)] : [x, y, x, y];
    } else if (Array.isArray(c)) c.forEach(visit);
  };
  for (const l of layers) {
    if (!l.visible || !l.data) continue;
    for (const f of l.data.features) if (f.geometry && "coordinates" in f.geometry) visit(f.geometry.coordinates);
  }
  return b;
}

function paintFor(l: MapLayer): { type: string; paint: Record<string, unknown> } {
  const color = l.colorMatch
    ? ["match", ["to-string", ["get", l.colorMatch.prop]], ...Object.entries(l.colorMatch.colors).flat(), l.color]
    : l.color;
  const op = l.opacity ?? 1;
  if (l.kind === "point") {
    const r = l.weightProp
      ? ["interpolate", ["linear"], ["coalesce", ["to-number", ["get", l.weightProp]], 0], 0, 4, 100, 10]
      : 6;
    return { type: "circle", paint: { "circle-color": color, "circle-radius": r, "circle-opacity": op,
      "circle-stroke-color": "#ffffff", "circle-stroke-width": 1.5 } };
  }
  if (l.kind === "line") return { type: "line", paint: { "line-color": color, "line-width": 2, "line-opacity": op } };
  if (l.kind === "heatmap") {
    return { type: "heatmap", paint: {
      "heatmap-weight": ["interpolate", ["linear"], ["coalesce", ["to-number", ["get", l.weightProp ?? "w"]], 0], 0, 0, 100, 1],
      "heatmap-radius": ["interpolate", ["linear"], ["zoom"], 10, 12, 15, 40],
      "heatmap-opacity": op,
      // single-hue sequential ramp (light → dark teal), transparent at zero density
      "heatmap-color": ["interpolate", ["linear"], ["heatmap-density"],
        0, "rgba(204,242,238,0)", 0.2, "#ccf2ee", 0.45, "#5fd3c4", 0.7, "#14b8a6", 1, "#0c5f59"],
    } };
  }
  return { type: "fill", paint: { "fill-color": color, "fill-opacity": 0.25 * op, "fill-outline-color": color } };
}

export function MapView({ layers, onFeatureClick, height = 520, search = true, focus }: {
  layers: MapLayer[];
  onFeatureClick?: (layerId: string, props: Record<string, unknown>, id: string | number | undefined) => void;
  height?: number;
  search?: boolean;
  focus?: [number, number] | null;
}) {
  const box = useRef<HTMLDivElement>(null);
  const map = useRef<maplibregl.Map | null>(null);
  const [ready, setReady] = useState(false);
  const [basemap, setBasemap] = useState(true);
  const [q, setQ] = useState("");
  const [hits, setHits] = useState<{ label: string; at: [number, number] }[]>([]);
  const fitted = useRef(false);
  const click = useRef(onFeatureClick);
  click.current = onFeatureClick;

  useEffect(() => {
    if (!box.current) return;
    const m = new maplibregl.Map({
      container: box.current,
      style: {
        version: 8,
        sources: { base: { type: "raster", tiles: [TILES], tileSize: 256,
          attribution: "© OpenStreetMap contributors" } },
        layers: [{ id: "bg", type: "background", paint: { "background-color": "#f2f6fb" } },
          { id: "base", type: "raster", source: "base" }],
      },
      center: [77.45, 8.2], zoom: 10, attributionControl: { compact: true },
    });
    m.addControl(new maplibregl.NavigationControl(), "top-right");
    m.addControl(new maplibregl.ScaleControl({ unit: "metric" }), "bottom-left");
    m.on("load", () => setReady(true));
    m.on("error", (e) => console.warn("map error", e.error?.message ?? e));
    if (import.meta.env.DEV) (window as unknown as { __jalnivaMap?: maplibregl.Map }).__jalnivaMap = m;
    map.current = m;
    return () => { m.remove(); map.current = null; };
  }, []);

  useEffect(() => {
    const m = map.current;
    if (m && ready) m.setLayoutProperty("base", "visibility", basemap ? "visible" : "none");
  }, [basemap, ready]);

  useEffect(() => {
    const m = map.current;
    if (!m || !ready) return;
    for (const l of layers) {
      const src = `src-${l.id}`, lid = `lyr-${l.id}`;
      const data = l.data ?? { type: "FeatureCollection", features: [] };
      const s = m.getSource(src) as GeoJSONSource | undefined;
      if (s) s.setData(data); else m.addSource(src, { type: "geojson", data, promoteId: "id" });
      const { type, paint } = paintFor(l);
      if (m.getLayer(lid) && m.getLayer(lid)!.type !== type) m.removeLayer(lid);
      if (!m.getLayer(lid)) {
        m.addLayer({ id: lid, type, source: src, paint } as maplibregl.LayerSpecification);
        m.on("click", lid, (e) => {
          const f = e.features?.[0] as MapGeoJSONFeature | undefined;
          if (!f) return;
          click.current?.(l.id, f.properties ?? {}, f.id);
          const title = String(f.properties?.[l.labelProp ?? "name"] ?? f.properties?.candidate_code ?? l.label);
          new maplibregl.Popup({ closeButton: true }).setLngLat(e.lngLat)
            .setHTML(`<strong>${title.replace(/[<>&]/g, "")}</strong><br/><span>${l.label}</span>`).addTo(m);
        });
        m.on("mouseenter", lid, () => (m.getCanvas().style.cursor = "pointer"));
        m.on("mouseleave", lid, () => (m.getCanvas().style.cursor = ""));
      } else {
        for (const [k, v] of Object.entries(paint)) m.setPaintProperty(lid, k, v);
      }
      m.setLayoutProperty(lid, "visibility", l.visible ? "visible" : "none");
    }
    if (!fitted.current) {
      const b = bboxOf(layers);
      if (b) {
        m.fitBounds(b, { padding: 40, maxZoom: 15, duration: 0 });
        fitted.current = true;
      }
    }
  }, [layers, ready]);

  useEffect(() => {
    if (focus && map.current) map.current.flyTo({ center: focus, zoom: 15 });
  }, [focus]);

  const doSearch = (text: string) => {
    setQ(text);
    const s = text.trim().toLowerCase();
    if (!s) { setHits([]); return; }
    const out: { label: string; at: [number, number] }[] = [];
    for (const l of layers) {
      for (const f of l.data?.features ?? []) {
        const p = f.properties ?? {};
        const name = String(p[l.labelProp ?? "name"] ?? p.candidate_code ?? p.name ?? "");
        if (name && name.toLowerCase().includes(s) && f.geometry?.type === "Point") {
          out.push({ label: `${name} · ${l.label}`, at: (f.geometry as GeoJSON.Point).coordinates as [number, number] });
        }
        if (out.length >= 8) break;
      }
    }
    setHits(out);
  };

  return (
    <div className="relative overflow-hidden rounded-lg border border-navy-100" style={{ height }}>
      <div ref={box} className="h-full w-full" aria-label="Interactive map" role="region" />
      <div className="absolute left-2 top-2 z-10 w-64 space-y-1">
        {search && (
          <input type="search" value={q} onChange={(e) => doSearch(e.target.value)} placeholder="Search sites (e.g. CD-0001)"
            aria-label="Search map features" className="w-full rounded-md border border-slate-300 bg-white/95 px-2 py-1 text-sm shadow" />
        )}
        {hits.length > 0 && (
          <ul className="rounded-md border border-slate-200 bg-white text-sm shadow">
            {hits.map((h) => (
              <li key={h.label}>
                <button className="w-full px-2 py-1 text-left hover:bg-teal-100" onClick={() => {
                  map.current?.flyTo({ center: h.at, zoom: 15 }); setHits([]);
                }}>{h.label}</button>
              </li>
            ))}
          </ul>
        )}
      </div>
      <label className="absolute bottom-8 right-2 z-10 flex items-center gap-1 rounded bg-white/95 px-2 py-1 text-xs shadow">
        <input type="checkbox" checked={basemap} onChange={(e) => setBasemap(e.target.checked)} /> Basemap (online)
      </label>
    </div>
  );
}

export function Legend({ layers }: { layers: MapLayer[] }) {
  return (
    <ul className="space-y-1 text-sm" aria-label="Map legend">
      {layers.filter((l) => l.visible).map((l) => (
        <li key={l.id}>
          {l.colorMatch ? (
            <div>
              <div className="font-medium text-navy-900">{l.label}</div>
              <ul className="ml-1">
                {Object.entries(l.colorMatch.colors).map(([k, c]) => (
                  <li key={k} className="flex items-center gap-2"><Swatch c={c} kind={l.kind} /> {k.replaceAll("_", " ")}</li>
                ))}
              </ul>
            </div>
          ) : l.kind === "heatmap" ? (
            <div>
              <div className="font-medium text-navy-900">{l.label}</div>
              <div className="mt-1 h-2 w-40 rounded" style={{ background: "linear-gradient(90deg,#ccf2ee,#5fd3c4,#14b8a6,#0c5f59)" }} />
              <div className="flex w-40 justify-between text-xs text-slate-500"><span>lower</span><span>higher</span></div>
            </div>
          ) : (
            <span className="flex items-center gap-2"><Swatch c={l.color} kind={l.kind} /> {l.label}</span>
          )}
        </li>
      ))}
    </ul>
  );
}

function Swatch({ c, kind }: { c: string; kind: MapLayer["kind"] }) {
  if (kind === "line") return <span className="inline-block h-0.5 w-5" style={{ background: c }} />;
  if (kind === "point") return <span className="inline-block h-3 w-3 rounded-full border border-white" style={{ background: c }} />;
  return <span className="inline-block h-3 w-4 border" style={{ background: `${c}40`, borderColor: c }} />;
}

/** Categorical colours for structure types: fixed order, validated default palette. */
export const STRUCTURE_COLORS: Record<string, string> = {
  check_dam: "#257de0",
  farm_pond: "#d95f02",
  percolation_tank: "#1b9e77",
  recharge_structure: "#7570b3",
  recharge_shaft: "#7570b3",
};
