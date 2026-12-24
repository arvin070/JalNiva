/**
 * Small SVG charts for one series (so: one colour, no legend). Each chart has a hover
 * tooltip and a "Show table" view so no value depends on colour or hover alone.
 * Colours: categorical slot 1 and the neutral inks of the default dataviz palette.
 */
import { useState, type ReactNode } from "react";

export const INK = {
  series: "#257de0",
  text: "#1f1f1f",
  secondary: "#666666",
  grid: "#e7e7e7",
  baseline: "#c2c2c2",
};

export interface Datum {
  label: string;
  value: number | null;
  note?: string;
}

function fmt(v: number) {
  return Math.abs(v) >= 100 ? v.toFixed(0) : Math.abs(v) >= 10 ? v.toFixed(1) : v.toFixed(2);
}

function Frame({ title, unit, table, children }: {
  title: string; unit: string; table: ReactNode; children: ReactNode;
}) {
  const [showTable, setShowTable] = useState(false);
  return (
    <figure className="space-y-2">
      <figcaption className="flex items-center justify-between text-sm">
        <span className="font-medium text-slate-800">{title}</span>
        <button className="text-xs text-slate-500 underline" onClick={() => setShowTable(!showTable)}>
          {showTable ? "Show chart" : "Show table"}
        </button>
      </figcaption>
      {showTable ? table : children}
      <p className="text-xs" style={{ color: INK.secondary }}>Units: {unit}</p>
    </figure>
  );
}

function DataTable({ rows, unit }: { rows: Datum[]; unit: string }) {
  return (
    <table className="w-full text-left text-xs">
      <thead style={{ color: INK.secondary }}><tr><th>Label</th><th>Value ({unit})</th><th /></tr></thead>
      <tbody>
        {rows.map((r) => (
          <tr key={r.label} className="border-t border-slate-100">
            <td className="py-0.5">{r.label}</td>
            <td>{r.value === null ? "no data" : fmt(r.value)}</td>
            <td style={{ color: INK.secondary }}>{r.note ?? ""}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** Vertical columns from a zero baseline (e.g. monthly rainfall). */
export function ColumnChart({ title, unit, data, height = 180 }: {
  title: string; unit: string; data: Datum[]; height?: number;
}) {
  const [hover, setHover] = useState<number | null>(null);
  const W = 640, padL = 44, padB = 22, padT = 18;
  const max = Math.max(1e-9, ...data.map((d) => d.value ?? 0));
  const band = (W - padL) / Math.max(1, data.length);
  const bar = Math.min(24, band * 0.6);
  const y = (v: number) => padT + (height - padT - padB) * (1 - v / max);
  const ticks = [0, max / 2, max];
  return (
    <Frame title={title} unit={unit} table={<DataTable rows={data} unit={unit} />}>
      <div className="relative">
        <svg viewBox={`0 0 ${W} ${height}`} className="w-full" role="img" aria-label={title}>
          {ticks.map((t) => (
            <g key={t}>
              <line x1={padL} x2={W} y1={y(t)} y2={y(t)} stroke={t === 0 ? INK.baseline : INK.grid} />
              <text x={padL - 6} y={y(t) + 3} textAnchor="end" fontSize="10" fill={INK.secondary}>{fmt(t)}</text>
            </g>
          ))}
          {data.map((d, i) => {
            const cx = padL + band * i + band / 2;
            const v = d.value ?? 0;
            const top = y(v), h = y(0) - top;
            return (
              <g key={d.label} onMouseEnter={() => setHover(i)} onMouseLeave={() => setHover(null)}>
                <rect x={cx - band / 2} y={padT} width={band} height={height - padT - padB} fill="transparent" />
                {d.value !== null && h > 0 && (
                  <path d={`M${cx - bar / 2},${y(0)} V${top + Math.min(4, h)} q0,-4 4,-4 h${bar - 8} q4,0 4,4 V${y(0)} Z`}
                    fill={INK.series} opacity={hover === null || hover === i ? 1 : 0.55} />
                )}
                <text x={cx} y={height - 6} textAnchor="middle" fontSize="10" fill={INK.secondary}>{d.label}</text>
              </g>
            );
          })}
        </svg>
        {hover !== null && (
          <div className="pointer-events-none absolute top-0 rounded border border-slate-200 bg-white px-2 py-1 text-xs shadow"
            style={{ left: `${((padL + (W - padL) / data.length * (hover + 0.5)) / W) * 100}%`, color: INK.text }}>
            <strong>{data[hover].label}</strong>: {data[hover].value === null ? "no data" : `${fmt(data[hover].value!)} ${unit}`}
            {data[hover].note && <div style={{ color: INK.secondary }}>{data[hover].note}</div>}
          </div>
        )}
      </div>
    </Frame>
  );
}

export interface RangeDatum { label: string; low: number; high: number; }

/** Horizontal low–high ranges around a dashed base reference line (sensitivity tornado). */
export function RangeChart({ title, unit, data, base, baseLabel }: {
  title: string; unit: string; data: RangeDatum[]; base: number; baseLabel: string;
}) {
  const [hover, setHover] = useState<number | null>(null);
  const W = 640, padL = 210, row = 30, padT = 20;
  const H = padT + row * data.length + 10;
  const lo = Math.min(base, ...data.map((d) => d.low));
  const hi = Math.max(base, ...data.map((d) => d.high));
  const x = (v: number) => padL + (W - padL - 20) * ((v - lo) / ((hi - lo) || 1));
  const rows: Datum[] = data.map((d) => ({ label: d.label, value: d.high - d.low,
    note: `${fmt(d.low)} – ${fmt(d.high)} ${unit}` }));
  return (
    <Frame title={title} unit={unit} table={<DataTable rows={rows} unit={`${unit} swing`} />}>
      <div className="relative">
        <svg viewBox={`0 0 ${W} ${H}`} className="w-full" role="img" aria-label={title}>
          {data.map((d, i) => {
            const yy = padT + row * i + row / 2;
            const w = Math.max(2, x(d.high) - x(d.low));
            return (
              <g key={d.label} onMouseEnter={() => setHover(i)} onMouseLeave={() => setHover(null)}>
                <rect x={0} y={yy - row / 2} width={W} height={row} fill="transparent" />
                <text x={padL - 8} y={yy + 3} textAnchor="end" fontSize="11" fill={INK.text}>{d.label}</text>
                <rect x={x(d.low)} y={yy - 7} width={w} height={14} rx={4} fill={INK.series}
                  opacity={hover === null || hover === i ? 1 : 0.55} />
              </g>
            );
          })}
          <line x1={x(base)} x2={x(base)} y1={padT - 6} y2={H - 6} stroke={INK.secondary}
            strokeWidth={1.5} strokeDasharray="6 4" />
          <text x={x(base) + 4} y={12} fontSize="10" fill={INK.secondary}>{baseLabel} {fmt(base)} {unit}</text>
        </svg>
        {hover !== null && (
          <div className="pointer-events-none absolute right-2 top-0 rounded border border-slate-200 bg-white px-2 py-1 text-xs shadow">
            <strong>{data[hover].label}</strong>: {fmt(data[hover].low)} – {fmt(data[hover].high)} {unit}
          </div>
        )}
      </div>
    </Frame>
  );
}
