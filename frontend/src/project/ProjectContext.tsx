/** The project every screen works on. The choice is a UI preference kept in localStorage. */
import { createContext, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { useApi } from "../api/useApi";
import type { Role } from "../auth/types";

export interface Project {
  id: string;
  organization_id: string;
  code: string;
  name: string;
  description: string | null;
  status: string;
  district: string | null;
  state: string | null;
  metric_crs_epsg: number;
  created_at: string;
  my_role: Role | null;
}

interface ProjectState {
  projects: Project[];
  project: Project | null;
  setProjectId: (id: string) => void;
  loading: boolean;
  error: unknown;
  reload: () => void;
}

const Ctx = createContext<ProjectState | null>(null);
const KEY = "jalniva.activeProject";

export function ProjectProvider({ children }: { children: ReactNode }) {
  const { data, loading, error, reload } = useApi<Project[]>("/projects");
  const [id, setId] = useState<string | null>(() => localStorage.getItem(KEY));
  const projects = useMemo(() => data ?? [], [data]);
  const project = projects.find((p) => p.id === id) ?? projects[0] ?? null;

  useEffect(() => {
    if (project && project.id !== id) setId(project.id);
  }, [project, id]);

  const value = useMemo<ProjectState>(() => ({
    projects, project, loading, error, reload,
    setProjectId: (pid: string) => {
      localStorage.setItem(KEY, pid);
      setId(pid);
    },
  }), [projects, project, loading, error, reload]);
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useProject(): ProjectState {
  const c = useContext(Ctx);
  if (!c) throw new Error("useProject must be used inside ProjectProvider");
  return c;
}

/** `/projects/{id}` prefix for the active project, or null when there is none. */
export function useBase(): string | null {
  const { project } = useProject();
  return project ? `/projects/${project.id}` : null;
}
