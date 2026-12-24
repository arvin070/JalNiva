import { useCallback, useEffect, useState } from "react";
import { ApiError } from "../api/client";
import { fetchHealth, type HealthReport } from "../api/health";

type State =
  | { kind: "loading" }
  | { kind: "ready"; report: HealthReport }
  | { kind: "error"; message: string };

export function SystemStatus() {
  const [state, setState] = useState<State>({ kind: "loading" });

  const load = useCallback(async () => {
    setState({ kind: "loading" });
    try {
      setState({ kind: "ready", report: await fetchHealth() });
    } catch (e) {
      setState({ kind: "error", message: e instanceof ApiError ? e.message : "Unknown error" });
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  return (
    <section className="rounded-lg border border-slate-200 bg-white p-5 shadow-sm">
      <div className="mb-4 flex items-center justify-between">
        <h2 className="text-lg font-semibold">System status</h2>
        <button
          onClick={() => void load()}
          className="rounded-md border border-slate-300 px-3 py-1 text-sm hover:bg-slate-100"
        >
          Refresh
        </button>
      </div>

      {state.kind === "loading" && <p className="text-sm text-slate-500">Checking services…</p>}

      {state.kind === "error" && (
        <p className="text-sm text-red-700">API unavailable: {state.message}</p>
      )}

      {state.kind === "ready" && (
        <>
          <p className="mb-3 text-sm">
            Overall:{" "}
            <StatusBadge ok={state.report.status === "ok"} label={state.report.status} /> · API v
            {state.report.version} · {state.report.environment}
          </p>
          <table className="w-full text-left text-sm">
            <thead className="text-slate-500">
              <tr>
                <th className="py-1">Component</th>
                <th>Status</th>
                <th>Latency</th>
                <th>Details</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(state.report.components).map(([name, c]) => (
                <tr key={name} className="border-t border-slate-100">
                  <td className="py-1 font-medium">{name}</td>
                  <td>
                    <StatusBadge ok={c.status === "ok"} label={c.error ?? c.status} />
                  </td>
                  <td>{c.latency_ms} ms</td>
                  <td className="text-slate-600">
                    {Object.entries(c.details)
                      .map(([k, v]) => `${k}: ${v}`)
                      .join(", ")}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <p className="mt-3 text-xs text-slate-400">
            Checked at {new Date(state.report.checked_at).toLocaleString()}
          </p>
        </>
      )}
    </section>
  );
}

function StatusBadge({ ok, label }: { ok: boolean; label: string }) {
  return (
    <span
      className={`rounded px-2 py-0.5 text-xs font-medium ${
        ok ? "bg-emerald-100 text-emerald-800" : "bg-red-100 text-red-800"
      }`}
    >
      {label}
    </span>
  );
}
