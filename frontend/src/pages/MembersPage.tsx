import { useCallback, useEffect, useState } from "react";
import { can, ROLE_LABELS } from "../auth/access";
import { useAuth } from "../auth/AuthContext";
import { session } from "../auth/session";
import type { Role } from "../auth/types";
import { Button, Card, ErrorNote, Field } from "../components/ui";

interface Member {
  user_id: string;
  email: string;
  full_name: string;
  designation: string | null;
  role: Role;
  is_active: boolean;
}

interface Invitation {
  id: string;
  email: string;
  role: Role;
  expires_at: string;
  accepted_at: string | null;
  revoked_at: string | null;
}

// Mirrors GRANTABLE_ROLES on the backend (which enforces it).
const GRANTABLE: Partial<Record<Role, Role[]>> = {
  administrator: ["administrator", "district_officer", "civil_engineer", "gis_analyst", "field_surveyor"],
  district_officer: ["civil_engineer", "gis_analyst", "field_surveyor"],
};

export function MembersPage() {
  const { me, membership } = useAuth();
  const orgId = membership?.organization_id;
  const [members, setMembers] = useState<Member[]>([]);
  const [invites, setInvites] = useState<Invitation[]>([]);
  const [error, setError] = useState<unknown>(null);
  const [email, setEmail] = useState("");
  const grantable = me?.is_platform_admin ? GRANTABLE.administrator! : GRANTABLE[membership?.role ?? "field_surveyor"] ?? [];
  const [role, setRole] = useState<Role>(grantable[grantable.length - 1] ?? "field_surveyor");
  const [created, setCreated] = useState<{ email: string; link: string } | null>(null);
  const mayManage = can(me, membership, "users:manage");

  const load = useCallback(() => {
    if (!orgId) return;
    session.request<Member[]>(`/organizations/${orgId}/members`).then(setMembers).catch(setError);
    session.request<Invitation[]>(`/organizations/${orgId}/invitations`).then(setInvites).catch(setError);
  }, [orgId]);
  useEffect(load, [load]);

  if (!orgId) return null;

  const act = async (fn: () => Promise<unknown>) => {
    setError(null);
    try {
      await fn();
      load();
    } catch (err) {
      setError(err);
    }
  };

  return (
    <>
      <ErrorNote error={error} />
      <Card title={`Members of ${membership?.organization_name}`}>
        <table className="w-full text-left text-sm">
          <thead className="text-slate-500">
            <tr><th className="py-1">Name</th><th>Email</th><th>Role</th><th>Status</th><th /></tr>
          </thead>
          <tbody>
            {members.map((m) => (
              <tr key={m.user_id} className="border-t border-slate-100">
                <td className="py-1">{m.full_name}</td>
                <td>{m.email}</td>
                <td>
                  {mayManage ? (
                    <select value={m.role} className="rounded border border-slate-300 px-1"
                      onChange={(e) => act(() => session.request(`/organizations/${orgId}/members/${m.user_id}`,
                        { method: "PATCH", body: { role: e.target.value } }))}>
                      {Object.entries(ROLE_LABELS).map(([v, l]) => <option key={v} value={v}>{l}</option>)}
                    </select>
                  ) : ROLE_LABELS[m.role]}
                </td>
                <td>{m.is_active ? "Active" : "Deactivated"}</td>
                <td className="text-right">
                  {mayManage && m.user_id !== me?.id && (
                    <Button variant={m.is_active ? "danger" : "secondary"}
                      onClick={() => act(() => session.request(`/organizations/${orgId}/members/${m.user_id}`,
                        { method: "PATCH", body: { is_active: !m.is_active } }))}>
                      {m.is_active ? "Deactivate" : "Reactivate"}
                    </Button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>

      <Card title="Invite someone">
        <form className="grid gap-4 sm:grid-cols-3" onSubmit={(e) => {
          e.preventDefault();
          act(async () => {
            const inv = await session.request<{ token: string; email: string; register_path: string }>(
              `/organizations/${orgId}/invitations`, { method: "POST", body: { email, role } });
            setCreated({ email: inv.email, link: `${window.location.origin}${inv.register_path}` });
            setEmail("");
          });
        }}>
          <Field label="Official email" type="email" required value={email}
            onChange={(e) => setEmail(e.target.value)} />
          <label className="block text-sm">
            <span className="mb-1 block font-medium text-slate-700">Role</span>
            <select value={role} onChange={(e) => setRole(e.target.value as Role)}
              className="w-full rounded-md border border-slate-300 px-3 py-2">
              {grantable.map((r) => <option key={r} value={r}>{ROLE_LABELS[r]}</option>)}
            </select>
          </label>
          <div className="flex items-end"><Button type="submit">Create invitation</Button></div>
        </form>
        {created && (
          <div className="mt-4 rounded-md border border-emerald-200 bg-emerald-50 p-3 text-sm">
            Invitation for <strong>{created.email}</strong>. This link is shown once; send it
            through an official channel:
            <code className="mt-2 block break-all rounded bg-white p-2 text-xs">{created.link}</code>
          </div>
        )}
        <h3 className="mb-2 mt-6 text-sm font-semibold">Invitations</h3>
        <ul className="space-y-1 text-sm">
          {invites.map((i) => {
            const state = i.accepted_at ? "accepted" : i.revoked_at ? "revoked"
              : new Date(i.expires_at) < new Date() ? "expired" : "pending";
            return (
              <li key={i.id} className="flex items-center justify-between border-t border-slate-100 py-1">
                <span>{i.email} · {ROLE_LABELS[i.role]} · {state}</span>
                {state === "pending" && (
                  <Button variant="secondary" onClick={() => act(() =>
                    session.request(`/organizations/${orgId}/invitations/${i.id}`, { method: "DELETE" }))}>
                    Revoke
                  </Button>
                )}
              </li>
            );
          })}
        </ul>
      </Card>
    </>
  );
}
