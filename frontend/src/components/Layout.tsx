import { useState } from "react";
import { NavLink, Outlet, useNavigate } from "react-router";
import { navFor } from "../auth/access";
import { useAuth } from "../auth/AuthContext";
import { useProject } from "../project/ProjectContext";
import { RoleBadge } from "./ui";

export function Layout() {
  const { me, membership, setActiveOrg, logout } = useAuth();
  const { projects, project, setProjectId, loading } = useProject();
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const items = navFor(me, membership);
  const groups = [...new Set(items.map((i) => i.group))];

  return (
    <div className="flex min-h-screen">
      <a href="#main" className="sr-only focus:not-sr-only focus:absolute focus:z-50 focus:bg-white focus:p-2">Skip to content</a>
      <aside className={`${open ? "block" : "hidden"} fixed inset-y-0 left-0 z-40 w-64 overflow-y-auto bg-navy-900 text-navy-100 lg:static lg:block`}>
        <div className="border-b border-navy-800 px-5 py-4">
          <div className="text-xl font-bold tracking-wide text-white">JALNIVA</div>
          <div className="text-xs text-teal-100/80">Water conservation decision support</div>
        </div>
        <nav aria-label="Main" className="space-y-4 px-3 py-4">
          {groups.map((g) => (
            <div key={g}>
              <div className="px-2 pb-1 text-[11px] font-semibold uppercase tracking-wider text-teal-500">{g}</div>
              {items.filter((i) => i.group === g).map((item) => (
                <NavLink key={item.to} to={item.to} end={item.to === "/"} onClick={() => setOpen(false)}
                  className={({ isActive }) => `block rounded-md px-2 py-1.5 text-sm ${isActive ? "bg-teal-700 font-medium text-white" : "text-navy-100 hover:bg-navy-800 hover:text-white"}`}>
                  {item.label}
                </NavLink>
              ))}
            </div>
          ))}
        </nav>
      </aside>
      <div className="min-w-0 flex-1">
        <header className="sticky top-0 z-30 border-b border-navy-100 bg-white">
          <div className="flex flex-wrap items-center gap-3 px-4 py-2.5">
            <button className="rounded-md border border-navy-100 px-2 py-1 text-sm lg:hidden" onClick={() => setOpen(!open)}
              aria-expanded={open} aria-label="Toggle navigation">☰</button>
            <label className="flex items-center gap-2 text-sm">
              <span className="font-medium text-navy-800">Project</span>
              <select aria-label="Active project" value={project?.id ?? ""} disabled={loading || projects.length === 0}
                onChange={(e) => setProjectId(e.target.value)}
                className="max-w-[20rem] rounded-md border border-slate-300 px-2 py-1">
                {projects.length === 0 && <option value="">{loading ? "Loading…" : "No projects"}</option>}
                {projects.map((p) => <option key={p.id} value={p.id}>{p.code} · {p.name}</option>)}
              </select>
            </label>
            <div className="ml-auto flex flex-wrap items-center gap-3 text-sm">
              {me && me.memberships.length > 1 && (
                <select aria-label="Active organization" value={membership?.organization_id}
                  onChange={(e) => setActiveOrg(e.target.value)} className="rounded-md border border-slate-300 px-2 py-1">
                  {me.memberships.map((m) => <option key={m.organization_id} value={m.organization_id}>{m.organization_name}</option>)}
                </select>
              )}
              <span className="text-slate-700">{me?.full_name}</span>
              {membership && <RoleBadge label={membership.role_label} />}
              {me?.is_platform_admin && <RoleBadge label="Platform admin" />}
              <button className="text-slate-500 underline hover:text-navy-900"
                onClick={async () => { await logout(); navigate("/login"); }}>Sign out</button>
            </div>
          </div>
        </header>
        <main id="main" className="mx-auto max-w-7xl space-y-5 px-4 py-6 lg:px-8">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
