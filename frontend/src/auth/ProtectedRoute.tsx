import type { ReactNode } from "react";
import { Navigate, useLocation } from "react-router";
import { can } from "./access";
import { useAuth } from "./AuthContext";

export function ProtectedRoute({
  children,
  permission,
}: {
  children: ReactNode;
  permission?: string;
}) {
  const { me, ready, membership } = useAuth();
  const location = useLocation();

  if (!ready) return <p className="p-8 text-sm text-slate-500">Restoring session…</p>;
  if (!me) return <Navigate to="/login" replace state={{ from: location.pathname }} />;
  if (!can(me, membership, permission)) {
    return (
      <div className="rounded-lg border border-amber-200 bg-amber-50 p-6 text-sm text-amber-900">
        Your role in this organization does not include access to this page.
      </div>
    );
  }
  return <>{children}</>;
}
