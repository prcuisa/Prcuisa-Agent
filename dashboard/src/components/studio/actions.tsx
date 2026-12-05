"use client";
import { useActionState, useState, useTransition } from "react";
import { Button } from "@/components/ui/button";
import { OPEN_TASK_STATUSES } from "@/lib/status";
import {
  cancelTask, createTask, decideApproval, retryTask, updateAgent, updateSchedule, type ActionResult,
} from "@/app/(studio)/actions";

function Feedback({ result }: { result: ActionResult | null }) {
  if (!result) return null;
  return result.ok ? (
    result.message ? <p role="status" className="text-xs text-muted-foreground">{result.message}</p> : null
  ) : (
    <p role="alert" className="text-xs text-destructive">{result.error}</p>
  );
}

function useAction() {
  const [pending, start] = useTransition();
  const [result, setResult] = useState<ActionResult | null>(null);
  const go = (fn: () => Promise<ActionResult>) => start(async () => setResult(await fn()));
  return { pending, result, go };
}

const WRITE_HINT = "Requires owner/admin role with MFA";

export function TaskActions({ id, status, canWrite }: { id: string; status: string; canWrite: boolean }) {
  const { pending, result, go } = useAction();
  const open = OPEN_TASK_STATUSES.includes(status);
  return (
    <div className="space-y-1">
      <div className="flex gap-2">
        {open && (
          <Button size="sm" variant="outline" disabled={!canWrite || pending} title={canWrite ? undefined : WRITE_HINT}
            onClick={() => { if (confirm("Cancel this task and its open subtasks?")) go(() => cancelTask(id)); }}>
            Cancel
          </Button>
        )}
        {status === "FAILED" && (
          <Button size="sm" variant="outline" disabled={!canWrite || pending} title={canWrite ? undefined : WRITE_HINT}
            onClick={() => go(() => retryTask(id))}>
            Retry
          </Button>
        )}
      </div>
      <Feedback result={result} />
    </div>
  );
}

export function ApprovalDecision({ id, canWrite }: { id: string; canWrite: boolean }) {
  const { pending, result, go } = useAction();
  const [note, setNote] = useState("");
  return (
    <div className="space-y-2">
      <input value={note} onChange={(e) => setNote(e.target.value)} maxLength={500} placeholder="Note (optional)"
        aria-label="Decision note" disabled={!canWrite}
        className="h-8 w-full rounded-md border bg-background px-2 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring" />
      <div className="flex gap-2">
        <Button size="sm" disabled={!canWrite || pending} title={canWrite ? undefined : WRITE_HINT}
          onClick={() => go(() => decideApproval(id, "approve", note))}>Approve</Button>
        <Button size="sm" variant="outline" disabled={!canWrite || pending} title={canWrite ? undefined : WRITE_HINT}
          onClick={() => go(() => decideApproval(id, "reject", note))}>Reject</Button>
      </div>
      <Feedback result={result} />
    </div>
  );
}

export function AgentControls({ slug, status, daily, monthly, runLimit, canWrite }: {
  slug: string; status: string; daily: number; monthly: number; runLimit: number; canWrite: boolean;
}) {
  const { pending, result, go } = useAction();
  const paused = status === "paused";
  const field = "h-8 w-28 rounded-md border bg-background px-2 text-sm tabular-nums outline-none focus-visible:ring-2 focus-visible:ring-ring";
  return (
    <div className="space-y-3">
      <Button size="sm" variant={paused ? "default" : "outline"} disabled={!canWrite || pending || status === "busy"}
        title={canWrite ? undefined : WRITE_HINT}
        onClick={() => go(() => updateAgent(slug, { status: paused ? "idle" : "paused" }))}>
        {paused ? "Resume agent" : "Pause agent"}
      </Button>
      <form className="flex flex-wrap items-end gap-3"
        onSubmit={(e) => {
          e.preventDefault();
          const f = new FormData(e.currentTarget);
          go(() => updateAgent(slug, {
            daily_budget_usd: Number(f.get("daily")), monthly_budget_usd: Number(f.get("monthly")),
            daily_run_limit: Number(f.get("runs")),
          }));
        }}>
        <label className="space-y-1 text-xs text-muted-foreground"><span className="block">Daily budget (USD)</span>
          <input name="daily" type="number" min={0} step="0.01" defaultValue={daily} disabled={!canWrite} className={field} /></label>
        <label className="space-y-1 text-xs text-muted-foreground"><span className="block">Monthly budget (USD)</span>
          <input name="monthly" type="number" min={0} step="0.01" defaultValue={monthly} disabled={!canWrite} className={field} /></label>
        <label className="space-y-1 text-xs text-muted-foreground"><span className="block">Runs per day</span>
          <input name="runs" type="number" min={0} step="1" defaultValue={runLimit} disabled={!canWrite} className={field} /></label>
        <Button size="sm" type="submit" variant="outline" disabled={!canWrite || pending}>Save limits</Button>
      </form>
      <Feedback result={result} />
    </div>
  );
}

export function NewTaskForm({ agents, canWrite, engineRunning }: { agents: { slug: string; name: string }[]; canWrite: boolean; engineRunning: boolean }) {
  const [result, action, pending] = useActionState(createTask, null);
  const disabled = !canWrite || !engineRunning;
  return (
    <form action={action} className="space-y-2">
      <textarea name="request" required minLength={3} maxLength={8000} rows={3} disabled={disabled} aria-label="Task request"
        placeholder={engineRunning ? "Describe what you need. Arthur plans and delegates it." : "Task execution is unavailable: no AI model provider is configured."}
        className="w-full rounded-md border bg-background p-2 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring" />
      <div className="flex flex-wrap items-center gap-2">
        <select name="agent" disabled={disabled} aria-label="Assign to" className="h-8 rounded-md border bg-background px-2 text-sm">
          <option value="">Arthur (plan &amp; delegate)</option>
          {agents.filter((a) => a.slug !== "arthur").map((a) => <option key={a.slug} value={a.slug}>{a.name} directly</option>)}
        </select>
        <Button size="sm" type="submit" disabled={disabled || pending}>{pending ? "Submitting…" : "Create task"}</Button>
      </div>
      <Feedback result={result} />
    </form>
  );
}

export function ScheduleControls({ id, enabled, cron, canWrite }: { id: string; enabled: boolean; cron: string; canWrite: boolean }) {
  const { pending, result, go } = useAction();
  const [expr, setExpr] = useState(cron);
  return (
    <div className="space-y-1">
      <div className="flex flex-wrap items-center gap-2">
        <input value={expr} onChange={(e) => setExpr(e.target.value)} aria-label="Cron expression" disabled={!canWrite}
          className="h-7 w-32 rounded-md border bg-background px-2 font-mono text-xs outline-none focus-visible:ring-2 focus-visible:ring-ring" />
        {expr.trim() !== cron && (
          <Button size="xs" variant="outline" disabled={!canWrite || pending} onClick={() => go(() => updateSchedule(id, { cron_expression: expr }))}>Save</Button>
        )}
        <Button size="xs" variant={enabled ? "outline" : "default"} disabled={!canWrite || pending} title={canWrite ? undefined : WRITE_HINT}
          onClick={() => go(() => updateSchedule(id, { enabled: !enabled }))}>{enabled ? "Disable" : "Enable"}</Button>
      </div>
      <Feedback result={result} />
    </div>
  );
}
