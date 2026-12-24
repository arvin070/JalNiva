import { useEffect, useRef, useState } from "react";
import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import { GLTFLoader } from "three/examples/jsm/loaders/GLTFLoader.js";

/* eslint-disable @typescript-eslint/no-explicit-any */
export interface Layer { node: string; layer: string; group: "before" | "after"; [k: string]: unknown; }
export interface Manifest {
  label: string; candidate_code: string; structure_type: string; vertical_exaggeration: number;
  flow_angle_rad: number; water_levels_above_bed_m: number[]; layers: Layer[];
  extent_m: { x: [number, number]; y: [number, number] };
}

const LAYER_NAMES: Record<string, string> = {
  terrain: "Terrain", water_surface: "Water surface", proposed_structure: "Proposed structure",
  drainage_path: "Drainage path", inundation_boundary: "Inundation boundary",
  affected_land_parcel: "Land parcels", existing_structure: "Existing structures",
};

/**
 * Three.js viewer for a JALNIVA conceptual GLB: orbit/zoom, layer visibility,
 * before/after works, water level, a cross-section clipping plane and point-to-point
 * measurement on the model (distances are corrected for vertical exaggeration).
 */
export function ModelViewer({ glb, manifest }: { glb: ArrayBuffer; manifest: Manifest }) {
  const host = useRef<HTMLDivElement>(null);
  const api = useRef<{ nodes: THREE.Object3D[]; plane: THREE.Plane; render: () => void } | null>(null);
  const layers = Array.from(new Set(manifest.layers.map((l) => l.layer)));
  const [visible, setVisible] = useState<Record<string, boolean>>(
    Object.fromEntries(layers.map((l) => [l, true])));
  const [after, setAfter] = useState(true);
  const [level, setLevel] = useState(manifest.water_levels_above_bed_m.length - 1);
  const [section, setSection] = useState<number | null>(null);
  const [measure, setMeasure] = useState(false);
  const [points, setPoints] = useState<THREE.Vector3[]>([]);
  const half = Math.max(...manifest.extent_m.x.map(Math.abs), ...manifest.extent_m.y.map(Math.abs));

  useEffect(() => {
    const el = host.current!;
    const renderer = new THREE.WebGLRenderer({ antialias: true });
    renderer.setPixelRatio(window.devicePixelRatio);
    renderer.setSize(el.clientWidth, 480);
    renderer.localClippingEnabled = true;
    el.appendChild(renderer.domElement);
    const scene = new THREE.Scene();
    scene.background = new THREE.Color("#f4f6f8");
    const camera = new THREE.PerspectiveCamera(45, el.clientWidth / 480, 1, half * 20);
    camera.position.set(half * 0.9, half * 0.7, half * 0.9);
    const controls = new OrbitControls(camera, renderer.domElement);
    controls.addEventListener("change", () => renderer.render(scene, camera));
    scene.add(new THREE.HemisphereLight(0xffffff, 0x777777, 1.6));
    const sun = new THREE.DirectionalLight(0xffffff, 1.4);
    sun.position.set(half, half * 2, half * 0.5);
    scene.add(sun);
    const a = manifest.flow_angle_rad;
    const plane = new THREE.Plane(new THREE.Vector3(Math.cos(a), 0, -Math.sin(a)), half * 2);
    const nodes: THREE.Object3D[] = [];
    new GLTFLoader().parse(glb.slice(0), "", (g) => {
      g.scene.traverse((o: any) => {
        if (o.isMesh) {
          o.material.clippingPlanes = [plane];
          o.material.side = THREE.DoubleSide;
          if (o.userData.layer === "water_surface") { o.material.transparent = true; o.material.opacity = 0.6; }
        }
        if (o.userData?.layer) nodes.push(o);
      });
      scene.add(g.scene);
      api.current = { nodes, plane, render: () => renderer.render(scene, camera) };
      renderer.render(scene, camera);
      el.dispatchEvent(new Event("jalniva-loaded"));
    });
    const ray = new THREE.Raycaster();
    const onClick = (ev: MouseEvent) => {
      if (!el.dataset.measure) return;
      const r = renderer.domElement.getBoundingClientRect();
      ray.setFromCamera(new THREE.Vector2(((ev.clientX - r.left) / r.width) * 2 - 1,
        -((ev.clientY - r.top) / r.height) * 2 + 1), camera);
      const hit = ray.intersectObjects(nodes.filter((n) => n.visible), true)[0];
      if (hit) setPoints((p) => (p.length >= 2 ? [hit.point] : [...p, hit.point]));
    };
    renderer.domElement.addEventListener("click", onClick);
    return () => {
      renderer.domElement.removeEventListener("click", onClick);
      controls.dispose(); renderer.dispose(); el.innerHTML = "";
    };
  }, [glb, manifest, half]);

  useEffect(() => {
    const v = api.current;
    if (!v) return;
    v.nodes.forEach((n) => {
      const d = n.userData;
      let show = visible[d.layer] ?? true;
      if (d.group === "after" && !after) show = false;
      if (d.layer === "water_surface") show = show && d.fill_fraction === (level + 1) / manifest.water_levels_above_bed_m.length;
      n.visible = show;
    });
    v.plane.constant = section === null ? half * 2 : -section;
    v.render();
  });
  useEffect(() => { if (host.current) host.current.dataset.measure = measure ? "1" : ""; }, [measure]);

  const ve = manifest.vertical_exaggeration;
  let dist: string | null = null;
  if (points.length === 2) {
    const [p, q] = points;
    const horiz = Math.hypot(p.x - q.x, p.z - q.z);
    const dz = (p.y - q.y) / ve;
    dist = `horizontal ${horiz.toFixed(1)} m · height difference ${dz.toFixed(2)} m · slope distance ${Math.hypot(horiz, dz).toFixed(1)} m`;
  }

  return (
    <div className="space-y-3">
      <p className="rounded-md bg-amber-50 px-3 py-2 text-sm font-medium text-amber-900">
        {manifest.label}{ve !== 1 ? ` · vertical exaggeration ×${ve}` : ""}
      </p>
      <div ref={host} className="w-full overflow-hidden rounded-md border border-slate-200" />
      <div className="flex flex-wrap gap-x-6 gap-y-2 text-sm">
        {layers.map((l) => (
          <label key={l} className="flex items-center gap-1">
            <input type="checkbox" checked={visible[l]}
              onChange={(e) => setVisible({ ...visible, [l]: e.target.checked })} />
            {LAYER_NAMES[l] ?? l}
          </label>))}
      </div>
      <div className="flex flex-wrap items-center gap-6 text-sm">
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={after} onChange={(e) => setAfter(e.target.checked)} />
          After works (uncheck for before)
        </label>
        <label className="flex items-center gap-2">
          Water level
          <input type="range" min={0} max={manifest.water_levels_above_bed_m.length - 1} value={level}
            onChange={(e) => setLevel(Number(e.target.value))} />
          {manifest.water_levels_above_bed_m[level]} m above bed
        </label>
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={section !== null}
            onChange={(e) => setSection(e.target.checked ? 0 : null)} />
          Cross-section
          {section !== null && (
            <input type="range" min={-half} max={half} step={1} value={section}
              onChange={(e) => setSection(Number(e.target.value))} />)}
        </label>
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={measure}
            onChange={(e) => { setMeasure(e.target.checked); setPoints([]); }} />
          Measure (click two points)
        </label>
      </div>
      {dist && <p className="text-sm text-slate-700">{dist}</p>}
    </div>
  );
}
