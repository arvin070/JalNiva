import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import type { ReactNode } from "react";
import { activeMembership } from "./access";
import { session } from "./session";
import type { Me, Membership } from "./types";

interface AuthState {
  me: Me | null;
  ready: boolean;
  membership: Membership | null;
  setActiveOrg: (id: string) => void;
  login: (email: string, password: string) => Promise<void>;
  register: (token: string, name: string, password: string) => Promise<void>;
  logout: () => Promise<void>;
  reload: () => Promise<void>;
}

const AuthContext = createContext<AuthState | null>(null);
const ORG_KEY = "jalniva.activeOrg"; // only a UI preference, never a credential

export function AuthProvider({ children }: { children: ReactNode }) {
  const [me, setMe] = useState<Me | null>(null);
  const [ready, setReady] = useState(false);
  const [orgId, setOrgId] = useState<string | null>(() => localStorage.getItem(ORG_KEY));

  useEffect(() => {
    const off = session.onChange((t) => setMe(t?.user ?? null));
    // Restore a session from the refresh cookie on page load.
    session
      .refresh()
      .catch(() => null)
      .finally(() => setReady(true));
    return () => {
      off();
    };
  }, []);

  const setActiveOrg = useCallback((id: string) => {
    localStorage.setItem(ORG_KEY, id);
    setOrgId(id);
  }, []);

  const value = useMemo<AuthState>(
    () => ({
      me,
      ready,
      membership: activeMembership(me, orgId),
      setActiveOrg,
      login: async (email, password) => {
        await session.login(email, password);
      },
      register: async (token, name, password) => {
        await session.register(token, name, password);
      },
      logout: () => session.logout(),
      reload: async () => setMe(await session.request<Me>("/users/me")),
    }),
    [me, ready, orgId, setActiveOrg],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthState {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth must be used inside AuthProvider");
  return ctx;
}
