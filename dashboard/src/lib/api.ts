import "server-only";
import { getAccessToken } from "@/lib/dal";

// Server-side only: the browser never talks to internal URLs, and never sees another user's data.
export const API_URL = process.env.API_INTERNAL_URL ?? "http://localhost:8000";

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

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

async function call<T>(method: string, path: string, body?: unknown): Promise<T> {
  const token = await getAccessToken();
  let res: Response;
  try {
    res = await fetch(`${API_URL}/api/v1${path}`, {
      method,
      cache: "no-store",
      signal: AbortSignal.timeout(15000),
      headers: { Authorization: `Bearer ${token}`, ...(body !== undefined ? { "Content-Type": "application/json" } : {}) },
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
  } catch {
    throw new ApiError(503, "The backend API is unreachable.");
  }
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const j = await res.json();
      detail = typeof j.detail === "string" ? j.detail : Array.isArray(j.detail) ? (j.detail[0]?.msg ?? detail) : detail;
    } catch {}
    throw new ApiError(res.status, detail);
  }
  return (await res.json()) as T;
}

export const apiGet = <T,>(path: string) => call<T>("GET", path);
export const apiSend = <T,>(method: "POST" | "PATCH", path: string, body?: unknown) => call<T>(method, path, body);

/** Resolves to the data, or to the ApiError (so pages can render it). Anything else, including redirects, propagates. */
export async function attempt<T>(p: Promise<T>): Promise<T | ApiError> {
  try {
    return await p;
  } catch (e) {
    if (e instanceof ApiError) return e;
    throw e;
  }
}
