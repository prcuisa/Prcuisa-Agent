import { Suspense } from "react";
import type { Metadata } from "next";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { BarChart } from "@/components/studio/bar-chart";
import { duration } from "@/components/studio/format";
import { LoadError, PageHeader, Skeleton, Stat, Table, td } from "@/components/studio/page-parts";
import { ApiError, apiGet, attempt } from "@/lib/api";
import type { Analytics } from "@/lib/types";

export const metadata: Metadata = { title: "Analytics" };

export default function AnalyticsPage() {
  return (
    <div className="mx-auto max-w-6xl space-y-6">
      <PageHeader title="Analytics" description="Last 30 days, computed from task and run records." />
      <Suspense fallback={<Skeleton className="h-96" />}><Body /></Suspense>
    </div>
  );
}

async function Body() {
  const a = await attempt(apiGet<Analytics>("/analytics?days=30"));
  if (a instanceof ApiError) return <LoadError error={a} />;
  const completed = a.per_agent.reduce((n, r) => n + r.completed, 0);
  const failed = a.per_agent.reduce((n, r) => n + r.failed, 0);
  const finished = completed + failed;
  return (
    <>
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Stat testId="stat-completed" label="Tasks completed" value={completed} />
        <Stat label="Success rate" value={finished ? `${Math.round((completed / finished) * 100)}%` : "—"} hint={finished ? `${failed} failed` : "No finished tasks yet"} />
        <Stat label="Agent runs" value={a.runs.total} hint={a.runs.total ? `${a.runs.succeeded} succeeded` : undefined} />
        <Stat label="Run time p50 / p95" value={a.runs.p50_ms != null ? `${(a.runs.p50_ms / 1000).toFixed(1)} s` : "—"}
          hint={a.runs.p95_ms != null ? `p95 ${(a.runs.p95_ms / 1000).toFixed(1)} s` : undefined} />
      </div>
      <Card>
        <CardHeader><CardTitle className="text-base">Finished tasks per day</CardTitle></CardHeader>
        <CardContent>
          <BarChart title="Finished tasks per day" unit="count"
            series={[{ name: "Completed", color: "var(--viz-1)" }, { name: "Failed", color: "var(--viz-2)" }]}
            data={a.per_day.map((d) => ({ label: d.day, values: [d.completed, d.failed] }))} />
        </CardContent>
      </Card>
      <Table head={["Agent", "Completed", "Failed", "Blocked", "Cancelled", "Retries", "Avg. time"]} testId="analytics-agents">
        {a.per_agent.map((r) => (
          <tr key={r.slug}><td className={td}>{r.name}</td>
            {[r.completed, r.failed, r.blocked, r.cancelled, r.retries].map((v, i) => <td key={i} className={`${td} tabular-nums`}>{v}</td>)}
            <td className={`${td} tabular-nums`}>{duration(r.avg_seconds)}</td></tr>
        ))}
      </Table>
    </>
  );
}
