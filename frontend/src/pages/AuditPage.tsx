import { useEffect, useState } from "react";
import { useAuth } from "../auth/AuthContext";
import { session } from "../auth/session";
import { Card, ErrorNote } from "../components/ui";

interface Entry {
  id: number;
  occurred_at: string;
  actor_email: string | null;
  action: string;
  outcome: string;
  entity_type: string | null;
  entity_id: string | null;
  ip_address: string | null;
  details: Record<string, unknown>;
}

export function AuditPage() {
  const { membership } = useAuth();
  const [entries, setEntries] = useState<Entry[]>([]);
  const [error, setError] = useState<unknown>(null);
  const [action, setAction] = useState("");

  useEffect(() => {
    if (!membership) return;
    const q = new URLSearchParams({ organization_id: membership.organization_id, limit: "200" });
    if (action) q.set("action", action);
    session.request<Entry[]>(`/audit-logs?${q}`).then(setEntries).catch(setError);
  }, [membership, action]);

  return (
    <Card
      title="Audit log"
      actions={
        <input placeholder="Filter by action, e.g. auth.login" value={action}
          onChange={(e) => setAction(e.target.value.trim())}
          className="rounded-md border border-slate-300 px-2 py-1 text-sm" />
      }
    >
      <p className="mb-3 text-xs text-slate-500">Append-only. Entries cannot be edited or deleted.</p>
      <ErrorNote error={error} />
      <table className="w-full text-left text-xs">
        <thead className="text-slate-500">
          <tr><th className="py-1">When</th><th>Who</th><th>Action</th><th>Outcome</th><th>Entity</th><th>Details</th></tr>
        </thead>
        <tbody>
          {entries.map((e) => (
            <tr key={e.id} className="border-t border-slate-100 align-top">
              <td className="whitespace-nowrap py-1">{new Date(e.occurred_at).toLocaleString()}</td>
              <td>{e.actor_email ?? "-"}</td>
              <td className="font-mono">{e.action}</td>
              <td className={e.outcome === "success" ? "text-emerald-700" : "text-red-700"}>{e.outcome}</td>
              <td>{e.entity_type ?? ""}</td>
              <td className="max-w-xs truncate font-mono text-slate-500" title={JSON.stringify(e.details)}>
                {JSON.stringify(e.details)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </Card>
  );
}
