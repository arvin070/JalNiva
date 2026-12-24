import { useEffect, useState } from "react";
import { useNavigate, useSearchParams } from "react-router";
import { apiRequest } from "../api/client";
import { useAuth } from "../auth/AuthContext";
import { Button, Card, ErrorNote, Field, RoleBadge } from "../components/ui";

interface Preview {
  organization_name: string;
  email: string;
  role_label: string;
  expires_at: string;
}

export function RegisterPage() {
  const [params] = useSearchParams();
  const token = params.get("token") ?? "";
  const { register } = useAuth();
  const navigate = useNavigate();
  const [preview, setPreview] = useState<Preview | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");

  useEffect(() => {
    if (!token) return;
    apiRequest<Preview>(`/auth/invitations/${encodeURIComponent(token)}`)
      .then(setPreview)
      .catch(setError);
  }, [token]);

  if (!token) {
    return <p className="mx-auto mt-24 max-w-md text-sm">This page needs an invitation link.</p>;
  }

  return (
    <div className="mx-auto mt-16 max-w-md">
      <h1 className="mb-4 text-2xl font-bold text-sky-800">Accept invitation</h1>
      {!preview ? (
        <ErrorNote error={error} />
      ) : (
        <Card>
          <p className="mb-4 text-sm">
            <strong>{preview.organization_name}</strong> invited <strong>{preview.email}</strong> as{" "}
            <RoleBadge label={preview.role_label} />.
          </p>
          <form
            className="space-y-4"
            onSubmit={async (e) => {
              e.preventDefault();
              setError(null);
              if (password !== confirm) {
                setError(new Error("mismatch"));
                return;
              }
              try {
                await register(token, name, password);
                navigate("/", { replace: true });
              } catch (err) {
                setError(err);
              }
            }}
          >
            <Field label="Full name" required minLength={2} value={name}
              onChange={(e) => setName(e.target.value)} />
            <Field label="Password (12+ characters, mixed types)" type="password"
              autoComplete="new-password" required value={password}
              onChange={(e) => setPassword(e.target.value)} />
            <Field label="Confirm password" type="password" autoComplete="new-password" required
              value={confirm} onChange={(e) => setConfirm(e.target.value)} />
            {error instanceof Error && error.message === "mismatch" ? (
              <p className="text-sm text-red-700">Passwords do not match.</p>
            ) : (
              <ErrorNote error={error} />
            )}
            <Button type="submit" className="w-full">Create account</Button>
          </form>
        </Card>
      )}
    </div>
  );
}
