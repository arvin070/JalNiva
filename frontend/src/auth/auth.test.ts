import { describe, expect, it } from "vitest";
import { activeMembership, can, NAV_ITEMS, navFor } from "./access";
import { Session } from "./session";
import type { Me, Membership, Role } from "./types";

const PERMS: Record<Role, string[]> = {
  administrator: ["users:invite", "users:manage", "audit:read", "project:create", "project:read"],
  district_officer: ["users:invite", "audit:read", "project:create", "project:read"],
  civil_engineer: ["project:read", "structure:write"],
  gis_analyst: ["project:read", "dataset:import"],
  field_surveyor: ["project:read", "survey:submit"],
};

const membership = (role: Role, org = "org-1"): Membership => ({
  organization_id: org, organization_name: "Org", role, role_label: role, permissions: PERMS[role],
});

const me = (memberships: Membership[], platform = false): Me => ({
  id: "u1", email: "u@example.com", full_name: "U", phone: null, designation: null,
  department: null, is_platform_admin: platform, last_login_at: null, memberships,
});

describe("role-specific navigation", () => {
  const labels = (role: Role) => {
    const m = membership(role);
    return navFor(me([m]), m).map((i) => i.label);
  };

  it("shows management pages to Administrators and District Officers only", () => {
    for (const role of ["administrator", "district_officer"] as Role[]) {
      expect(labels(role)).toContain("Members & invitations");
      expect(labels(role)).toContain("Audit log");
    }
    for (const role of ["civil_engineer", "gis_analyst", "field_surveyor"] as Role[]) {
      expect(labels(role)).not.toContain("Members & invitations");
      expect(labels(role)).not.toContain("Audit log");
      expect(labels(role)).toContain("District overview");
      expect(labels(role)).toContain("Permission tracker");
    }
  });

  it("platform admins see everything; signed-out users nothing", () => {
    expect(navFor(me([], true), null).length).toBe(NAV_ITEMS.length);
    expect(navFor(null, null)).toEqual([]);
    expect(can(null, null)).toBe(false);
  });

  it("uses the role of the active organization", () => {
    const user = me([membership("field_surveyor", "a"), membership("administrator", "b")]);
    expect(activeMembership(user, "b")?.role).toBe("administrator");
    expect(activeMembership(user, "missing")?.role).toBe("field_surveyor");
    expect(can(user, activeMembership(user, "a"), "audit:read")).toBe(false);
  });
});

describe("Session", () => {
  const json = (status: number, body: unknown) =>
    new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  const token = (t: string) => ({ access_token: t, token_type: "bearer", expires_at: "", user: me([]) });

  it("runs only one refresh at a time (rotation would treat a parallel one as theft)", async () => {
    let refreshes = 0;
    const fake = (async (url: string) => {
      if (url.endsWith("/auth/refresh")) {
        refreshes += 1;
        await new Promise((r) => setTimeout(r, 5));
        return json(200, token("A"));
      }
      return json(404, {});
    }) as unknown as typeof fetch;
    const s = new Session(fake);
    await Promise.all([s.refresh(), s.refresh(), s.refresh()]);
    expect(refreshes).toBe(1);
    expect(s.accessToken).toBe("A");
  });

  it("refreshes once on 401 and retries with the new token", async () => {
    const seen: (string | undefined)[] = [];
    const fake = (async (url: string, init?: RequestInit) => {
      if (url.endsWith("/auth/refresh")) return json(200, token("fresh"));
      const auth = (init?.headers as Record<string, string>)?.Authorization;
      seen.push(auth);
      return auth === "Bearer fresh" ? json(200, { ok: true }) : json(401, { error: { code: "unauthorized", message: "x" } });
    }) as unknown as typeof fetch;
    const s = new Session(fake);
    await expect(s.request("/users/me")).resolves.toEqual({ ok: true });
    expect(seen).toEqual([undefined, "Bearer fresh"]);
  });

  it("treats a failed refresh as signed out", async () => {
    const fake = (async () => json(401, { error: { code: "unauthorized", message: "x" } })) as unknown as typeof fetch;
    const s = new Session(fake);
    await expect(s.refresh()).resolves.toBeNull();
    expect(s.accessToken).toBeNull();
  });
});
