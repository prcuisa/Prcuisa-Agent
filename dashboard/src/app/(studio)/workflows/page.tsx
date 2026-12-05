import { Suspense } from "react";
import type { Metadata } from "next";
import Link from "next/link";
import { usd, when } from "@/components/studio/format";
import { LoadError, PageHeader, Skeleton, Table, td } from "@/components/studio/page-parts";
import { ApiError, apiGet, attempt } from "@/lib/api";
import type { Workflows } from "@/lib/types";

export const metadata: Metadata = { title: "Workflows" };

export default function WorkflowsPage() {
  return (
    <div className="mx-auto max-w-6xl space-y-6">
      <PageHeader title="Workflows" description="Recurring agent schedules and n8n automations." />
      <Suspense fallback={<Skeleton className="h-96" />}><List /></Suspense>
    </div>
  );
}

async function List() {
  const w = await attempt(apiGet<Workflows>("/workflows"));
  if (w instanceof ApiError) return <LoadError error={w} />;
  return (
    <div className="space-y-4">
      <ul className="space-y-1 text-sm">
        <li data-testid="scheduler-state">Scheduler: {w.scheduler_running ? "running" : <span className="text-warning">not running. Schedules are stored but not executed yet (Phase 6).</span>}</li>
        <li>n8n: {w.n8n_configured ? "configured" : <span className="text-muted-foreground">not configured (set N8N_BASE_URL and N8N_WEBHOOK_SECRET)</span>}</li>
      </ul>
      <Table head={["Agent", "Schedule", "Cron", "Cost cap", "Enabled", "Last run"]} testId="schedules-table">
        {w.schedules.map((s) => (
          <tr key={s.id}>
            <td className={td}><Link className="hover:underline" href={`/employees/${s.agent_slug}`}>{s.agent_name}</Link></td>
            <td className={td}><p className="font-medium">{s.name}</p><p className="line-clamp-2 max-w-md text-xs text-muted-foreground">{s.prompt_template}</p></td>
            <td className={`${td} font-mono text-xs`}>{s.cron_expression}<p className="text-muted-foreground">{s.timezone}</p></td>
            <td className={`${td} tabular-nums`}>{s.max_cost_usd != null ? usd(s.max_cost_usd, 2) : "—"}</td>
            <td className={td}>{s.enabled ? "yes" : "no"}</td><td className={`${td} text-xs`}>{when(s.last_run_at)}</td>
          </tr>
        ))}
      </Table>
    </div>
  );
}
