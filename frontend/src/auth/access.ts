/**
 * Role-aware navigation. This only decides what the UI shows; the backend enforces every
 * permission again on each request.
 */

import type { Me, Membership, Role } from "./types";

export const ROLE_LABELS: Record<Role, string> = {
  administrator: "Administrator",
  district_officer: "District Officer",
  civil_engineer: "Civil Engineer",
  gis_analyst: "GIS Analyst",
  field_surveyor: "Field Surveyor",
};

export interface NavItem {
  to: string;
  label: string;
  group: string;
  /** Permission needed in the active organization; undefined = any signed-in member. */
  permission?: string;
}

export const NAV_ITEMS: NavItem[] = [
  { to: "/", label: "District overview", group: "Overview" },
  { to: "/projects", label: "Projects", group: "Overview" },
  { to: "/assistant", label: "Assistant (EN/தமிழ்)", group: "Overview" },
  { to: "/map", label: "GIS map & layers", group: "Analysis" },
  { to: "/watersheds", label: "Watershed explorer", group: "Analysis" },
  { to: "/hydrology", label: "Rainfall & runoff", group: "Analysis" },
  { to: "/suitability", label: "Suitability heatmap", group: "Analysis" },
  { to: "/compare", label: "Compare sites", group: "Analysis" },
  { to: "/risk", label: "Risk & land", group: "Analysis" },
  { to: "/engineering", label: "Engineering workspace", group: "Planning" },
  { to: "/model", label: "3D viewer", group: "Planning" },
  { to: "/budget", label: "Budget optimisation", group: "Planning" },
  { to: "/field", label: "Field verification", group: "Planning" },
  { to: "/field-app", label: "Field app (offline)", group: "Planning", permission: "survey:submit" },
  { to: "/documents", label: "Documents", group: "Governance" },
  { to: "/permits", label: "Permission tracker", group: "Governance" },
  { to: "/reports", label: "Reports (DPR)", group: "Governance" },
  { to: "/members", label: "Members & invitations", group: "Administration", permission: "users:invite" },
  { to: "/audit", label: "Audit log", group: "Administration", permission: "audit:read" },
  { to: "/profile", label: "My account", group: "Administration" },
];

export function activeMembership(me: Me | null, orgId: string | null): Membership | null {
  if (!me || me.memberships.length === 0) return null;
  return me.memberships.find((m) => m.organization_id === orgId) ?? me.memberships[0];
}

export function can(me: Me | null, membership: Membership | null, permission?: string): boolean {
  if (!me) return false;
  if (!permission) return true;
  if (me.is_platform_admin) return true;
  return membership?.permissions.includes(permission) ?? false;
}

export function navFor(me: Me | null, membership: Membership | null): NavItem[] {
  return NAV_ITEMS.filter((item) => can(me, membership, item.permission));
}
