import { useCallback, useEffect, useState } from "react";
import { useNavigate } from "react-router";
import { useAuth } from "../auth/AuthContext";
import { session } from "../auth/session";
import { Button, Card, ErrorNote, Field, RoleBadge } from "../components/ui";

interface SessionRow {
  id: string;
  created_at: string;
  last_used_at: string;
  user_agent: string | null;
  ip_address: string | null;
  current: boolean;
}

export function ProfilePage() {
  const { me, reload, logout } = useAuth();
  const navigate = useNavigate();
  const [profile, setProfile] = useState({
    full_name: me?.full_name ?? "", designation: me?.designation ?? "",
    department: me?.department ?? "", phone: me?.phone ?? "",
  });
  const [pw, setPw] = useState({ current_password: "", new_password: "" });
  const [sessions, setSessions] = useState<SessionRow[]>([]);
  const [error, setError] = useState<unknown>(null);
  const [notice, setNotice] = useState("");

  const loadSessions = useCallback(() => {
    session.request<SessionRow[]>("/auth/sessions").then(setSessions).catch(setError);
  }, []);
  useEffect(loadSessions, [loadSessions]);

  const run = async (fn: () => Promise<unknown>, done: string) => {
    setError(null);
    setNotice("");
    try {
      await fn();
      setNotice(done);
    } catch (err) {
      setError(err);
    }
  };

  return (
    <>
      {notice && <p className="rounded-md bg-emerald-50 p-3 text-sm text-emerald-800">{notice}</p>}
      <ErrorNote error={error} />
      <Card title="Profile">
        <p className="mb-4 text-sm text-slate-600">{me?.email}</p>
        <div className="mb-4 flex flex-wrap gap-2">
          {me?.memberships.map((m) => (
            <span key={m.organization_id} className="text-sm">
              {m.organization_name} <RoleBadge label={m.role_label} />
            </span>
          ))}
        </div>
        <form className="grid gap-4 sm:grid-cols-2" onSubmit={(e) => {
          e.preventDefault();
          run(async () => {
            await session.request("/users/me", { method: "PATCH", body: profile });
            await reload();
          }, "Profile saved.");
        }}>
          <Field label="Full name" value={profile.full_name}
            onChange={(e) => setProfile({ ...profile, full_name: e.target.value })} />
          <Field label="Designation" value={profile.designation}
            onChange={(e) => setProfile({ ...profile, designation: e.target.value })} />
          <Field label="Department" value={profile.department}
            onChange={(e) => setProfile({ ...profile, department: e.target.value })} />
          <Field label="Phone" value={profile.phone}
            onChange={(e) => setProfile({ ...profile, phone: e.target.value })} />
          <div><Button type="submit">Save profile</Button></div>
        </form>
      </Card>

      <Card title="Change password">
        <form className="grid gap-4 sm:grid-cols-3" onSubmit={(e) => {
          e.preventDefault();
          run(async () => {
            await session.request("/users/me/password", { method: "POST", body: pw });
            setPw({ current_password: "", new_password: "" });
            loadSessions();
          }, "Password changed. Your other sessions were signed out.");
        }}>
          <Field label="Current password" type="password" autoComplete="current-password" required
            value={pw.current_password} onChange={(e) => setPw({ ...pw, current_password: e.target.value })} />
          <Field label="New password" type="password" autoComplete="new-password" required
            value={pw.new_password} onChange={(e) => setPw({ ...pw, new_password: e.target.value })} />
          <div className="flex items-end"><Button type="submit">Change password</Button></div>
        </form>
      </Card>

      <Card title="Signed-in sessions" actions={
        <Button variant="danger" onClick={() => run(async () => {
          await session.request("/auth/logout-all", { method: "POST" });
          await logout();
          navigate("/login");
        }, "")}>Sign out everywhere</Button>
      }>
        <ul className="space-y-1 text-sm">
          {sessions.map((s) => (
            <li key={s.id} className="flex items-center justify-between border-t border-slate-100 py-1">
              <span>
                {s.user_agent?.slice(0, 60) || "Unknown device"} · {s.ip_address ?? "-"} · last used{" "}
                {new Date(s.last_used_at).toLocaleString()} {s.current && <strong>(this session)</strong>}
              </span>
              {!s.current && (
                <Button variant="secondary" onClick={() => run(async () => {
                  await session.request(`/auth/sessions/${s.id}`, { method: "DELETE" });
                  loadSessions();
                }, "Session revoked.")}>Revoke</Button>
              )}
            </li>
          ))}
        </ul>
      </Card>
    </>
  );
}
