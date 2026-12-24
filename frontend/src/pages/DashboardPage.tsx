/** District overview: every figure is read from the API for the projects the user can see. */
import { Link } from "react-router";
import { useApi } from "../api/useApi";
import { useAuth } from "../auth/AuthContext";
import { Async, DataTable, ErrorBox, Loading, Notice, PageHeader, Panel, Pill, Stat, fmt, inr } from "../components/kit";
import { SystemStatus } from "../components/SystemStatus";
import { useProject } from "../project/ProjectContext";

interface LayerCount { name: string; count: number }
interface Kind { kind: string; count: number; latest_at: string }
interface PermitDash {
  totals: { cases: number; open: number; officially_decided: number; overdue: number };
  departments: { department: string; open: number; overdue: number; objections: number }[];
}
interface Dpr { id: string; title: string; scope: string; version: { version: number; status: string } }
interface Estimate { id: string; title: string; status: string; label?: string; capital?: { expected?: number } }

export function DashboardPage() {
  const { me, membership } = useAuth();
  const { projects, project, loading, error } = useProject();
  const base = project ? `/projects/${project.id}` : null;
  const layers = useApi<LayerCount[]>(base && `${base}/layers`);
  const kinds = useApi<Kind[]>(base && `${base}/analysis-results/kinds`);
  const permits = useApi<PermitDash>(base && `${base}/permit-dashboard`);
  const dprs = useApi<Dpr[]>(base && `${base}/dpr`);
  const costs = useApi<Estimate[]>(base && `${base}/cost-estimates`);

  const count = (n: string) => layers.data?.find((l) => l.name === n)?.count;
  const districts = [...new Set(projects.map((p) => p.district ?? "District not recorded"))];
  const demoCost = costs.data?.some((c) => (c.label ?? "").includes("DEMONSTRATION"));
  const capital = costs.data?.reduce((s, c) => s + (c.capital?.expected ?? 0), 0);

  return (
    <>
      <PageHeader title="District overview"
        subtitle={membership ? <>Signed in as <strong>{membership.role_label}</strong> in <strong>{membership.organization_name}</strong> · {me?.full_name}</> : "You are not a member of any organization yet."} />
      {loading && <Loading />}
      <ErrorBox error={error} />
      {!loading && projects.length === 0 && (
        <Notice>No projects are visible to you yet. <Link className="underline" to="/projects">Create or open a project</Link>.</Notice>
      )}
      {projects.length > 0 && (
        <Panel title="Projects by district">
          <DataTable rows={projects} rowKey={(p) => p.id} searchable={projects.length > 8}
            columns={[
              { key: "code", label: "Code" }, { key: "name", label: "Project" },
              { key: "district", label: "District", value: (p) => p.district ?? "—" },
              { key: "status", label: "Status", render: (p) => <Pill value={p.status} /> },
              { key: "my_role", label: "My role", value: (p) => (p.my_role ?? "—").replaceAll("_", " ") },
            ]} />
          <p className="mt-2 text-xs text-slate-500">{projects.length} project(s) across {districts.length} district(s): {districts.join(", ")}.</p>
        </Panel>
      )}
      {project && (
        <>
          <h2 className="pt-2 text-lg font-semibold text-navy-900">{project.code} · {project.name}</h2>
          {project.description && <p className="-mt-3 text-sm text-slate-600">{project.description}</p>}
          <ErrorBox error={layers.error} />
          <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
            <Stat label="Candidate sites" value={layers.loading ? "…" : fmt(count("candidate-sites"))} note="from the candidate-sites layer" />
            <Stat label="Watersheds" value={layers.loading ? "…" : fmt(count("watersheds"))} note="delineated units" />
            <Stat label="Field surveys" value={layers.loading ? "…" : fmt(count("surveys"))} note="recorded visits" />
            <Stat label="Open permission cases" value={permits.loading ? "…" : fmt(permits.data?.totals.open)}
              note={permits.data ? `${permits.data.totals.overdue} overdue · ${permits.data.totals.officially_decided} officially decided` : undefined} />
          </div>
          <div className="grid gap-4 lg:grid-cols-2">
            <Panel title="Analyses on record">
              <Async state={kinds} empty={(k) => (k.length ? null : "No analyses have been run for this project.")}>
                {(k) => (
                  <DataTable rows={k} rowKey={(r) => r.kind} searchable={false} columns={[
                    { key: "kind", label: "Analysis", value: (r) => r.kind.replaceAll("_", " ") },
                    { key: "count", label: "Runs", align: "right" },
                    { key: "latest_at", label: "Latest", value: (r) => r.latest_at.slice(0, 16).replace("T", " ") },
                  ]} />
                )}
              </Async>
            </Panel>
            <Panel title="Costs and reports">
              <Async state={costs} empty={(c) => (c.length ? null : "No cost estimates yet.")}>
                {(c) => (
                  <div className="space-y-2 text-sm">
                    <p>{c.length} cost estimate(s); sum of expected capital: <strong>{inr(capital)}</strong></p>
                    {demoCost && <Notice tone="warn">At least one estimate uses DEMONSTRATION rates; figures are illustrative only.</Notice>}
                  </div>
                )}
              </Async>
              <div className="mt-3">
                <Async state={dprs} empty={(d) => (d.length ? null : "No DPR compiled yet.")}>
                  {(d) => (
                    <ul className="space-y-1 text-sm">
                      {d.map((r) => <li key={r.id} className="flex items-center gap-2"><Pill value={r.version.status} /> v{r.version.version} · {r.title}</li>)}
                    </ul>
                  )}
                </Async>
              </div>
            </Panel>
          </div>
          {permits.data && permits.data.departments.length > 0 && (
            <Panel title="Permission workload by department">
              <DataTable rows={permits.data.departments} rowKey={(d) => d.department} searchable={false} columns={[
                { key: "department", label: "Department", value: (d) => d.department.replaceAll("_", " ") },
                { key: "open", label: "Open", align: "right" },
                { key: "objections", label: "Objections", align: "right" },
                { key: "overdue", label: "Overdue", align: "right" },
              ]} />
            </Panel>
          )}
        </>
      )}
      <SystemStatus />
    </>
  );
}
