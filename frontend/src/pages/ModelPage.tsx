import { useEffect, useState } from "react";
import { session } from "../auth/session";
import { type Manifest, ModelViewer } from "../components/ModelViewer";
import { Button, Card, ErrorNote } from "../components/ui";
import { useProject } from "../project/ProjectContext";

interface Site { candidate_id: string; candidate_code: string; structure_type: string; status: string; }
interface Alt { design_id: string; title: string; status: string; material: string | null; }
interface DmSite { candidate_id: string; design_alternatives: Alt[][]; }
interface Event { at: string | null; kind: string; title: string; }
interface Digital { sites: DmSite[]; timeline: Event[]; notice: string; }
interface PartCheck { watertight: boolean; printable: boolean; issues: string[]; extent_mm: number[]; }
interface MiniMeta { label: string; horizontal_scale: string; vertical_exaggeration: number;
  overall_extent_mm: number[]; fits_print_bed: boolean; notes: string[];
  parts: Record<string, PartCheck>; detachable_parts: string[]; }

async function download(path: string, name: string) {
  const buf = await session.binary(path);
  const url = URL.createObjectURL(new Blob([buf]));
  const a = document.createElement("a");
  a.href = url; a.download = name; a.click();
  URL.revokeObjectURL(url);
}

export function ModelPage() {
  const { project } = useProject();
  const pid = project?.id ?? "";
  const [sites, setSites] = useState<Site[]>([]);
  const [cid, setCid] = useState("");
  const [ve, setVe] = useState(2);
  const [model, setModel] = useState<{ glb: ArrayBuffer; manifest: Manifest } | null>(null);
  const [digital, setDigital] = useState<Digital | null>(null);
  const [designId, setDesignId] = useState("");
  const [mini, setMini] = useState<MiniMeta | null>(null);
  const [error, setError] = useState<unknown>(null);

  useEffect(() => {
    if (!pid) return;
    setSites([]); setModel(null); setError(null);
    session.request<{ candidates: Site[] }>(`/projects/${pid}/water-storage/latest`)
      .then((r) => {
        const ok = r.candidates.filter((c) => c.status === "estimated");
        setSites(ok); setCid(ok[0]?.candidate_id ?? "");
      }).catch(setError);
  }, [pid]);
  useEffect(() => {
    if (!pid || !cid) return;
    setDesignId(""); setMini(null);
    session.request<Digital>(`/projects/${pid}/digital-model?candidate_id=${cid}`)
      .then(setDigital).catch(setError);
  }, [pid, cid]);
  useEffect(() => {
    if (!pid || !cid) return;
    setModel(null);
    const q = `ve=${ve}${designId ? `&design_id=${designId}` : ""}`;
    const base = `/projects/${pid}/viz/candidates/${cid}`;
    Promise.all([session.request<Manifest>(`${base}/manifest?${q}`),
                 session.binary(`${base}/model.glb?${q}`)])
      .then(([manifest, glb]) => setModel({ glb, manifest })).catch(setError);
  }, [pid, cid, ve, designId]);

  const q = `ve=${ve}${designId ? `&design_id=${designId}` : ""}`;
  const base = `/projects/${pid}/viz/candidates/${cid}`;
  const phys = `/projects/${pid}/physical/candidates/${cid}`;
  const pq = designId ? `?design_id=${designId}` : "";
  const alts = digital?.sites.find((s) => s.candidate_id === cid)?.design_alternatives
    .find((g) => g.some((a) => a.status === "concept_reviewed")) ?? [];
  const code = sites.find((s) => s.candidate_id === cid)?.candidate_code ?? "site";
  return (
    <Card title="3D site model (conceptual)" actions={
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <select aria-label="Site" value={cid} onChange={(e) => setCid(e.target.value)}
          className="rounded-md border border-slate-300 px-2 py-1">
          {sites.map((s) => <option key={s.candidate_id} value={s.candidate_id}>
            {s.candidate_code} · {s.structure_type}</option>)}
        </select>
        <label className="flex items-center gap-1">Vertical ×
          <select value={ve} onChange={(e) => setVe(Number(e.target.value))}
            className="rounded-md border border-slate-300 px-1 py-1">
            {[1, 2, 3, 5].map((v) => <option key={v} value={v}>{v}</option>)}
          </select>
        </label>
      </div>}>
      <ErrorNote error={error} />
      {!error && sites.length === 0 && (
        <p className="text-sm text-slate-500">
          No storage estimate with a reviewed design yet. Run the water storage estimate (M21) first.
        </p>)}
      {model && (
        <div className="space-y-3">
          <ModelViewer glb={model.glb} manifest={model.manifest} />
          {alts.length > 1 && (
            <label className="flex items-center gap-2 text-sm">Design alternative
              <select value={designId} onChange={(e) => setDesignId(e.target.value)}
                className="rounded-md border border-slate-300 px-2 py-1">
                <option value="">estimated design</option>
                {alts.map((a) => <option key={a.design_id} value={a.design_id}>
                  {a.title} ({a.material ?? "material not given"}, {a.status})</option>)}
              </select>
            </label>)}
          <div className="flex flex-wrap gap-2">
            <Button variant="secondary" onClick={() => download(`${base}/model.glb?${q}`,
              `jalniva_${code}_conceptual.glb`).catch(setError)}>Download GLB</Button>
            <Button variant="secondary" onClick={() => download(`${base}/model.gltf?${q}`,
              `jalniva_${code}_conceptual.gltf`).catch(setError)}>Download glTF</Button>
            <Button variant="secondary" onClick={() => session.request<MiniMeta>(`${phys}/check${pq}`)
              .then(setMini).catch(setError)}>Check printable miniature</Button>
          </div>
          {mini && (
            <div className="space-y-2 rounded-md border border-slate-200 p-3 text-sm">
              <p className="font-medium text-amber-900">{mini.label}</p>
              <p>Scale {mini.horizontal_scale} · vertical ×{mini.vertical_exaggeration} · {mini.overall_extent_mm.map(Math.round).join(" × ")} mm
                {mini.fits_print_bed ? "" : " · larger than the print bed"}</p>
              <ul className="list-disc pl-5">
                {Object.entries(mini.parts).map(([n, p]) => (
                  <li key={n}>{n}{mini.detachable_parts.includes(n) ? " (detachable)" : ""}: {p.watertight ? "watertight" : "NOT watertight"}
                    {p.issues.length ? ` · ${p.issues.join("; ")}` : ""}</li>))}
              </ul>
              {mini.notes.map((n) => <p key={n} className="text-slate-600">{n}</p>)}
              <div className="flex gap-2">
                <Button variant="secondary" onClick={() => download(`${phys}/miniature.zip${pq}`,
                  `jalniva_${code}_miniature.zip`).catch(setError)}>Download STL + 3MF (zip)</Button>
                <Button variant="secondary" onClick={() => download(`${phys}/miniature.3mf${pq}`,
                  `jalniva_${code}_miniature.3mf`).catch(setError)}>Download 3MF</Button>
              </div>
            </div>)}
        </div>)}
      {digital && digital.timeline.length > 0 && (
        <div className="mt-6">
          <h3 className="mb-2 font-semibold">Project timeline</h3>
          <ol className="space-y-1 border-l border-slate-200 pl-4 text-sm">
            {digital.timeline.map((e, i) => (
              <li key={i}><span className="text-slate-500">{e.at?.slice(0, 16).replace("T", " ")}</span> · {e.title}</li>))}
          </ol>
          <p className="mt-2 text-xs text-slate-500">{digital.notice}</p>
        </div>)}
    </Card>
  );
}
