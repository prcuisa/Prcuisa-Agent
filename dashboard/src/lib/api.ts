import "server-only";

// Server-side only: the browser never talks to internal URLs.
const API_URL = process.env.API_INTERNAL_URL ?? "http://localhost:8000";

export type ComponentHealth = {
  name: string;
  status: "ok" | "degraded" | "down" | "not_configured";
  latency_ms: number | null;
  detail: string | null;
};
export type HealthReport = { status: ComponentHealth["status"]; components: ComponentHealth[] };

export async function fetchHealth(): Promise<HealthReport | { error: string }> {
  try {
    const res = await fetch(`${API_URL}/health`, { cache: "no-store", signal: AbortSignal.timeout(5000) });
    return (await res.json()) as HealthReport;
  } catch (e) {
    return { error: e instanceof Error ? e.message : "API unreachable" };
  }
}
