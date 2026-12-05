"use server";
import { refresh } from "next/cache";
import { redirect } from "next/navigation";
import { ApiError, apiSend } from "@/lib/api";

export type ActionResult = { ok: true; message?: string } | { ok: false; error: string };

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const SLUG = /^[a-z][a-z0-9_]{1,31}$/;

// Every write is re-authorized by the backend (role, MFA, organization) and audited there.
async function run(fn: () => Promise<string | undefined>): Promise<ActionResult> {
  try {
    const message = await fn();
    refresh();
    return { ok: true, message };
  } catch (e) {
    if (e instanceof ApiError) return { ok: false, error: e.message };
    throw e;
  }
}

export async function cancelTask(id: string): Promise<ActionResult> {
  if (!UUID.test(id)) return { ok: false, error: "Invalid task id." };
  return run(async () => {
    const r = await apiSend<{ cancelled: number }>("POST", `/tasks/${id}/cancel`);
    return `Cancelled ${r.cancelled} task${r.cancelled === 1 ? "" : "s"}.`;
  });
}

export async function retryTask(id: string): Promise<ActionResult> {
  if (!UUID.test(id)) return { ok: false, error: "Invalid task id." };
  return run(async () => {
    const r = await apiSend<{ retried: boolean; will_run: boolean }>("POST", `/tasks/${id}/retry`);
    return r.will_run ? "Queued for retry." : "Re-queued. It will run once a model provider is configured.";
  });
}

export async function decideApproval(id: string, decision: "approve" | "reject", note: string): Promise<ActionResult> {
  if (!UUID.test(id) || (decision !== "approve" && decision !== "reject")) return { ok: false, error: "Invalid request." };
  return run(async () => {
    const r = await apiSend<{ status: string; executed: boolean }>("POST", `/approvals/${id}/decide`, {
      decision,
      note: note.trim().slice(0, 500) || null,
    });
    return r.status === "APPROVED" && !r.executed
      ? "Approved. No executor is connected for this action yet, so nothing was run."
      : `Marked ${r.status.toLowerCase()}.`;
  });
}

export async function updateAgent(
  slug: string,
  change: { status?: "idle" | "paused"; daily_budget_usd?: number; monthly_budget_usd?: number; daily_run_limit?: number },
): Promise<ActionResult> {
  if (!SLUG.test(slug)) return { ok: false, error: "Invalid agent." };
  return run(async () => {
    await apiSend("PATCH", `/agents/${slug}`, change);
    return "Saved.";
  });
}

export async function updateSchedule(
  id: string,
  change: { enabled?: boolean; cron_expression?: string },
): Promise<ActionResult> {
  if (!UUID.test(id)) return { ok: false, error: "Invalid schedule." };
  if (change.cron_expression !== undefined && !/^[0-9*/,\- ]{9,100}$/.test(change.cron_expression.trim()))
    return { ok: false, error: "Use 5 cron fields: minute hour day-of-month month day-of-week." };
  return run(async () => {
    const r = await apiSend<{ enabled: boolean; next_run_preview: string | null }>("PATCH", `/schedules/${id}`, {
      ...change,
      cron_expression: change.cron_expression?.trim(),
    });
    return r.enabled && r.next_run_preview
      ? `Enabled. Next run ${new Date(r.next_run_preview).toLocaleString("en-GB", { dateStyle: "medium", timeStyle: "short", timeZone: "Asia/Jakarta" })} WIB.`
      : r.enabled ? "Saved." : "Disabled.";
  });
}

export async function createTask(_: ActionResult | null, form: FormData): Promise<ActionResult> {
  const request = String(form.get("request") ?? "").trim();
  const agent = String(form.get("agent") ?? "").trim();
  if (request.length < 3) return { ok: false, error: "Describe the task in a few words." };
  let id: string;
  try {
    const r = await apiSend<{ id: string }>("POST", "/tasks", { request, agent: agent || null });
    id = r.id;
  } catch (e) {
    if (e instanceof ApiError) return { ok: false, error: e.message };
    throw e;
  }
  redirect(`/tasks/${id}`);
}
