/** Shared screen building blocks: states, status badges, tables, tabs. */
import { useMemo, useState, type ReactNode } from "react";
import { ApiError } from "../api/client";
import { useBlobUrl } from "../api/useApi";

export function PageHeader({ title, subtitle, actions }: {
  title: string; subtitle?: ReactNode; actions?: ReactNode;
}) {
  return (
    <div className="mb-5 flex flex-wrap items-end justify-between gap-3">
      <div>
        <h1 className="text-2xl font-semibold text-navy-900">{title}</h1>
        {subtitle && <p className="mt-1 text-sm text-slate-600">{subtitle}</p>}
      </div>
      {actions && <div className="flex flex-wrap gap-2">{actions}</div>}
    </div>
  );
}

export function Panel({ title, children, actions, className = "" }: {
  title?: string; children: ReactNode; actions?: ReactNode; className?: string;
}) {
  return (
    <section className={`rounded-lg border border-navy-100 bg-white p-4 shadow-sm ${className}`}>
      {(title || actions) && (
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          {title && <h2 className="text-base font-semibold text-navy-900">{title}</h2>}
          {actions}
        </div>
      )}
      {children}
    </section>
  );
}

export function Loading({ label = "Loading…" }: { label?: string }) {
  return (
    <div role="status" aria-live="polite" className="flex items-center gap-2 py-6 text-sm text-slate-600">
      <span className="h-4 w-4 animate-spin rounded-full border-2 border-teal-700 border-t-transparent" />
      {label}
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="rounded-md border border-dashed border-slate-300 bg-slate-50 p-4 text-sm text-slate-600">{children}</div>;
}

export function ErrorBox({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  if (!error) return null;
  const msg = error instanceof ApiError ? error.message : error instanceof Error ? error.message : "Something went wrong";
  const status = error instanceof ApiError ? error.status : null;
  const details = error instanceof ApiError && Array.isArray(error.body.details)
    ? (error.body.details as unknown[]).map((d) => (typeof d === "string" ? d : (d as { msg?: string }).msg ?? JSON.stringify(d)))
    : [];
  return (
    <div role="alert" className="flex items-start justify-between gap-3 rounded-md border border-critical/30 bg-critical-bg p-3 text-sm text-critical">
      <div>
        <strong>{status === 403 ? "Not permitted" : status === 404 ? "Not found" : "Error"}:</strong> {msg}
        {details.length > 0 && <ul className="mt-1 list-disc pl-5">{details.slice(0, 6).map((d, i) => <li key={i}>{d}</li>)}</ul>}
      </div>
      {onRetry && <button className="shrink-0 underline" onClick={onRetry}>Retry</button>}
    </div>
  );
}

/** Loading / error / empty wrapper for one API state. */
export function Async<T>({ state, empty, children }: {
  state: { data: T | null; error: unknown; loading: boolean; reload?: () => void };
  empty?: (d: T) => ReactNode | null;
  children: (d: T) => ReactNode;
}) {
  if (state.loading && !state.data) return <Loading />;
  if (state.error) return <ErrorBox error={state.error} onRetry={state.reload} />;
  if (!state.data) return null;
  const e = empty?.(state.data);
  return <>{e ? <Empty>{e}</Empty> : children(state.data)}</>;
}

export type Tone = "good" | "warn" | "serious" | "critical" | "info" | "neutral";
const TONES: Record<Tone, [string, string]> = {
  good: ["bg-good-bg text-good", "✓"],
  warn: ["bg-warn-bg text-warn", "!"],
  serious: ["bg-serious-bg text-serious", "▲"],
  critical: ["bg-critical-bg text-critical", "✕"],
  info: ["bg-info-bg text-info", "i"],
  neutral: ["bg-slate-100 text-slate-700", "•"],
};

/** Status pill: colour + icon + text, never colour alone. */
export function Status({ tone, children }: { tone: Tone; children: ReactNode }) {
  const [cls, icon] = TONES[tone];
  return (
    <span className={`inline-flex items-center gap-1 rounded px-2 py-0.5 text-xs font-medium ${cls}`}>
      <span aria-hidden>{icon}</span>{children}
    </span>
  );
}

export function toneFor(value: string | null | undefined): Tone {
  const v = (value ?? "").toLowerCase();
  // negations first: "not_verified" / "unverified" must never read as verified
  if (/(^|_)(not|no|un)[_a-z]*?(verified|approved|decision|ready|complete|suitable)/.test(v) || /unverified|not_/.test(v)) {
    return /not_suitable|not_permitted/.test(v) ? "critical" : v.startsWith("no_") ? "neutral" : "warn";
  }
  if (/(verified|approved|granted|succeeded|recommended|ok|ready|complete|concept_reviewed|solved|optimal)/.test(v)) return "good";
  if (/(reject|fail|block|critical|mismatch|missing_file|high_hazard|not_suitable)/.test(v)) return "critical";
  if (/(objection|overdue|high|serious|returned|further)/.test(v)) return "serious";
  if (/(draft|pending|review|submitted|conditional|undetermined|queued|running|unknown|preparing|medium)/.test(v)) return "warn";
  return "neutral";
}

export function Pill({ value }: { value: string | null | undefined }) {
  return <Status tone={toneFor(value)}>{(value ?? "—").replaceAll("_", " ")}</Status>;
}

export function Stat({ label, value, note }: { label: string; value: ReactNode; note?: ReactNode }) {
  return (
    <div className="rounded-lg border border-navy-100 bg-white p-4">
      <div className="text-xs font-medium uppercase tracking-wide text-slate-500">{label}</div>
      <div className="mt-1 text-2xl font-semibold text-navy-900">{value}</div>
      {note && <div className="mt-1 text-xs text-slate-500">{note}</div>}
    </div>
  );
}

export interface Column<T> {
  key: string;
  label: string;
  render?: (row: T) => ReactNode;
  value?: (row: T) => string | number | null | undefined;
  align?: "right";
}

/** Searchable, sortable table. Search matches every column's text value. */
export function DataTable<T>({ rows, columns, rowKey, onRowClick, selected, pageSize = 50, searchable = true, empty = "No rows." }: {
  rows: T[]; columns: Column<T>[]; rowKey: (r: T) => string; onRowClick?: (r: T) => void;
  selected?: string | null; pageSize?: number; searchable?: boolean; empty?: ReactNode;
}) {
  const [q, setQ] = useState("");
  const [sort, setSort] = useState<{ key: string; dir: 1 | -1 } | null>(null);
  const [page, setPage] = useState(0);
  const val = (c: Column<T>, r: T) => (c.value ? c.value(r) : (r as Record<string, unknown>)[c.key]) as string | number | null | undefined;
  const shown = useMemo(() => {
    let out = rows;
    if (q) {
      const s = q.toLowerCase();
      out = out.filter((r) => columns.some((c) => String(val(c, r) ?? "").toLowerCase().includes(s)));
    }
    if (sort) {
      const c = columns.find((x) => x.key === sort.key)!;
      out = [...out].sort((a, b) => {
        const x = val(c, a), y = val(c, b);
        if (x == null) return 1;
        if (y == null) return -1;
        return (x < y ? -1 : x > y ? 1 : 0) * sort.dir;
      });
    }
    return out;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rows, q, sort, columns]);
  const pages = Math.max(1, Math.ceil(shown.length / pageSize));
  const cur = Math.min(page, pages - 1);
  return (
    <div className="space-y-2">
      {searchable && (
        <input type="search" aria-label="Search table" placeholder="Search…" value={q}
          onChange={(e) => { setQ(e.target.value); setPage(0); }}
          className="w-full max-w-xs rounded-md border border-slate-300 px-3 py-1.5 text-sm" />
      )}
      <div className="overflow-x-auto rounded-md border border-slate-200">
        <table className="min-w-full text-sm">
          <thead className="bg-navy-50 text-left text-xs uppercase tracking-wide text-navy-800">
            <tr>
              {columns.map((c) => (
                <th key={c.key} scope="col" className={`px-3 py-2 ${c.align === "right" ? "text-right" : ""}`}>
                  <button className="font-semibold" onClick={() => setSort((s) => ({ key: c.key, dir: s?.key === c.key && s.dir === 1 ? -1 : 1 }))}>
                    {c.label}{sort?.key === c.key ? (sort.dir === 1 ? " ▲" : " ▼") : ""}
                  </button>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {shown.length === 0 && <tr><td className="px-3 py-4 text-slate-500" colSpan={columns.length}>{q ? "No matches." : empty}</td></tr>}
            {shown.slice(cur * pageSize, (cur + 1) * pageSize).map((r) => {
              const k = rowKey(r);
              return (
                <tr key={k} onClick={onRowClick ? () => onRowClick(r) : undefined}
                  className={`border-t border-slate-100 ${onRowClick ? "cursor-pointer hover:bg-teal-100/40" : ""} ${selected === k ? "bg-teal-100/60" : ""}`}>
                  {columns.map((c) => (
                    <td key={c.key} className={`px-3 py-2 align-top ${c.align === "right" ? "text-right tabular-nums" : ""}`}>
                      {c.render ? c.render(r) : String(val(c, r) ?? "—")}
                    </td>
                  ))}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      {pages > 1 && (
        <div className="flex items-center gap-2 text-xs text-slate-600">
          <button disabled={cur === 0} onClick={() => setPage(cur - 1)} className="underline disabled:opacity-40">Previous</button>
          Page {cur + 1} of {pages} · {shown.length} rows
          <button disabled={cur >= pages - 1} onClick={() => setPage(cur + 1)} className="underline disabled:opacity-40">Next</button>
        </div>
      )}
    </div>
  );
}

export function Tabs<K extends string>({ tabs, value, onChange }: {
  tabs: { key: K; label: string }[]; value: K; onChange: (k: K) => void;
}) {
  return (
    <div role="tablist" className="mb-4 flex flex-wrap gap-1 border-b border-navy-100">
      {tabs.map((t) => (
        <button key={t.key} role="tab" aria-selected={value === t.key} onClick={() => onChange(t.key)}
          className={`-mb-px border-b-2 px-3 py-2 text-sm ${value === t.key ? "border-teal-700 font-medium text-teal-800" : "border-transparent text-slate-600 hover:text-navy-900"}`}>
          {t.label}
        </button>
      ))}
    </div>
  );
}

export function Btn({ variant = "primary", className = "", ...p }: React.ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: "primary" | "secondary" | "danger" | "ghost";
}) {
  const v = {
    primary: "bg-teal-700 text-white hover:bg-teal-800",
    secondary: "border border-navy-100 bg-white text-navy-900 hover:bg-navy-50",
    danger: "border border-critical/40 bg-white text-critical hover:bg-critical-bg",
    ghost: "text-teal-800 underline hover:text-teal-700",
  }[variant];
  return <button {...p} className={`rounded-md px-3 py-1.5 text-sm font-medium disabled:cursor-not-allowed disabled:opacity-50 ${v} ${className}`} />;
}

export function Select({ label, value, onChange, options, className = "" }: {
  label: string; value: string; onChange: (v: string) => void;
  options: { value: string; label: string }[]; className?: string;
}) {
  return (
    <label className={`text-sm ${className}`}>
      <span className="mb-1 block font-medium text-slate-700">{label}</span>
      <select value={value} onChange={(e) => onChange(e.target.value)}
        className="w-full rounded-md border border-slate-300 bg-white px-2 py-1.5">
        {options.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
      </select>
    </label>
  );
}

export function Input({ label, ...p }: React.InputHTMLAttributes<HTMLInputElement> & { label: string }) {
  return (
    <label className="block text-sm">
      <span className="mb-1 block font-medium text-slate-700">{label}</span>
      <input {...p} className="w-full rounded-md border border-slate-300 px-2 py-1.5" />
    </label>
  );
}

/** Authenticated image (SVG chart, PNG preview) with loading and error states. */
export function AuthImage({ path, alt, type = "image/svg+xml", className = "" }: {
  path: string | null; alt: string; type?: string; className?: string;
}) {
  const { url, error } = useBlobUrl(path, type);
  if (error) return <ErrorBox error={error} />;
  if (!url) return <Loading label="Loading figure…" />;
  return <img src={url} alt={alt} className={`max-w-full ${className}`} />;
}

export function KV({ rows }: { rows: [string, ReactNode][] }) {
  return (
    <dl className="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1 text-sm">
      {rows.map(([k, v]) => (
        <div key={k} className="contents">
          <dt className="text-slate-500">{k}</dt>
          <dd className="text-navy-900">{v ?? "—"}</dd>
        </div>
      ))}
    </dl>
  );
}

export function Notice({ children, tone = "info" }: { children: ReactNode; tone?: Tone }) {
  const [cls, icon] = TONES[tone];
  return <div className={`flex gap-2 rounded-md p-3 text-sm ${cls}`}><span aria-hidden className="font-bold">{icon}</span><div>{children}</div></div>;
}

export const fmt = (v: number | null | undefined, d = 0) =>
  v == null || Number.isNaN(v) ? "—" : v.toLocaleString("en-IN", { maximumFractionDigits: d, minimumFractionDigits: d });
export const inr = (v: number | null | undefined) => (v == null ? "—" : `₹ ${fmt(v)}`);
export const date = (s: string | null | undefined) => (s ? s.slice(0, 10) : "—");
