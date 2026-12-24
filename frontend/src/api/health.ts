import { apiGet } from "./client";

export interface ComponentHealth {
  status: "ok" | "error";
  latency_ms: number;
  details: Record<string, string>;
  error: string | null;
}

export interface HealthReport {
  status: "ok" | "degraded";
  service: string;
  version: string;
  environment: string;
  checked_at: string;
  components: Record<string, ComponentHealth>;
}

export const fetchHealth = (fetchImpl?: typeof fetch) => apiGet<HealthReport>("/health", fetchImpl);
