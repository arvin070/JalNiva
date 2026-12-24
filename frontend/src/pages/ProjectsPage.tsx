import { useCallback, useEffect, useState } from "react";
import { can, ROLE_LABELS } from "../auth/access";
import { useAuth } from "../auth/AuthContext";
import { session } from "../auth/session";
import type { Role } from "../auth/types";
import { Button, Card, ErrorNote, Field } from "../components/ui";

interface Project {
  id: string;
  organization_id: string;
  code: string;
  name: string;
  status: string;
  district: string | null;
  metric_crs_epsg: number;
  my_role: Role | null;
}

export function ProjectsPage() {
  const { me, membership } = useAuth();
  const [projects, setProjects] = useState<Project[]>([]);
  const [error, setError] = useState<unknown>(null);
  const [code, setCode] = useState("");
  const [name, setName] = useState("");

  const load = useCallback(() => {
    session.request<Project[]>("/projects").then(setProjects).catch(setError);
  }, []);
  useEffect(load, [load]);

  const mayCreate = can(me, membership, "project:create");

  return (
    <>
      <Card title="Projects">
        <p className="mb-3 text-xs text-slate-500">
          Only projects you have access to are listed. Other projects are not shown.
        </p>
        <ErrorNote error={error} />
        <table className="w-full text-left text-sm">
          <thead className="text-slate-500">
            <tr><th className="py-1">Code</th><th>Name</th><th>Status</th><th>Your role</th><th>Metric CRS</th></tr>
          </thead>
          <tbody>
            {projects.map((p) => (
              <tr key={p.id} className="border-t border-slate-100">
                <td className="py-1 font-mono">{p.code}</td>
                <td>{p.name}</td>
                <td>{p.status}</td>
                <td>{p.my_role ? ROLE_LABELS[p.my_role] : "-"}</td>
                <td>EPSG:{p.metric_crs_epsg}</td>
              </tr>
            ))}
            {projects.length === 0 && (
              <tr><td colSpan={5} className="py-3 text-slate-500">No projects yet.</td></tr>
            )}
          </tbody>
        </table>
      </Card>
      {mayCreate && membership && (
        <Card title="New project">
          <form
            className="grid gap-4 sm:grid-cols-3"
            onSubmit={async (e) => {
              e.preventDefault();
              setError(null);
              try {
                await session.request("/projects", {
                  method: "POST",
                  body: { organization_id: membership.organization_id, code, name },
                });
                setCode("");
                setName("");
                load();
              } catch (err) {
                setError(err);
              }
            }}
          >
            <Field label="Code (e.g. KK-2027-01)" required pattern="[A-Z0-9][A-Z0-9_\-]*"
              value={code} onChange={(e) => setCode(e.target.value.toUpperCase())} />
            <Field label="Name" required minLength={2} value={name}
              onChange={(e) => setName(e.target.value)} />
            <div className="flex items-end"><Button type="submit">Create project</Button></div>
          </form>
        </Card>
      )}
    </>
  );
}
