import { Suspense } from "react";
import type { Metadata } from "next";
import Link from "next/link";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { STATUS_LABEL, StatusDot } from "@/components/status-dot";
import { usd } from "@/components/studio/format";
import { LoadError, Meter, PageHeader, Skeleton, Stat } from "@/components/studio/page-parts";
import { ApiError, apiGet, attempt, fetchHealth } from "@/lib/api";
import { getCurrentUser } from "@/lib/dal";
import { OPEN_TASK_STATUSES } from "@/lib/status";
import type { Overview } from "@/lib/types";

export const metadata: Metadata = { title: "Overview" };

export default function OverviewPage() {
  return (
    <div className="mx-auto max-w-6xl space-y-6">
      <PageHeader title="Overview" description="Live status of the PRCUISA AI Workforce, read from the backend." />
      <Suspense fallback={<Skeleton className="h-28" />}>
        <Metrics />
      </Suspense>
      <Suspense fallback={<Skeleton />}>
        <SystemStatus />
      </Suspense>
    </div>
  );
}


async function Metrics() {
  const o = await attempt(apiGet<Overview>("/overview"));
  if (o instanceof ApiError) return <LoadError error={o} />;
  const open = OPEN_TASK_STATUSES.reduce((n, s) => n + (o.tasks[s] ?? 0), 0);
  const agentsTotal = Object.values(o.agents).reduce((a, b) => a + b, 0);
  const today = Number(o.spend_today_usd);
  return (
    <div className="space-y-3">
      {!o.task_engine_running && (
        <p role="status" className="rounded-md border border-warning/40 bg-warning/10 px-3 py-2 text-sm">
          The task engine is not running: no AI model provider is configured. Tasks can be viewed but not executed.
        </p>
      )}
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Stat testId="stat-agents" label="Agents" value={agentsTotal}
          hint={Object.entries(o.agents).map(([k, v]) => `${v} ${k}`).join(" · ") || "none"} />
        <Stat testId="stat-open-tasks" label="Open tasks" value={open}
          hint={`${o.tasks.COMPLETED ?? 0} completed · ${o.tasks.FAILED ?? 0} failed today`} />
        <Link href="/approvals" className="rounded-xl focus-visible:ring-2 focus-visible:ring-ring">
          <Stat testId="stat-approvals" label="Pending approvals" value={o.pending_approvals} hint="Awaiting CEO decision" />
        </Link>
        <Stat testId="stat-spend" label="Spend today" value={usd(today)}
          hint={<span className="block space-y-1"><span>{usd(o.org_daily_budget_usd, 2)} daily budget · {o.model_calls_today} {o.model_calls_today === 1 ? "call" : "calls"}</span>
            <Meter value={today} max={o.org_daily_budget_usd} label="Organization daily budget used" /></span>} />
      </div>
    </div>
  );
}

async function SystemStatus() {
  await getCurrentUser(); // authoritative auth check before any data is rendered
  const report = await fetchHealth();
  if ("error" in report) {
    return (
      <Card className="ring-destructive/40">
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-base"><StatusDot status="down" /> Backend API unreachable</CardTitle>
          <CardDescription>{report.error}</CardDescription>
        </CardHeader>
      </Card>
    );
  }
  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-base">
          <StatusDot status={report.status} /> System {STATUS_LABEL[report.status].toLowerCase()}
        </CardTitle>
        <CardDescription>Reported by the API health endpoint at request time. <Link className="underline" href="/health">Details</Link></CardDescription>
      </CardHeader>
      <CardContent>
        <ul className="flex flex-wrap gap-x-5 gap-y-2 text-sm">
          {report.components.map((c) => (
            <li key={c.name} className="flex items-center gap-2"><StatusDot status={c.status} />{c.name.replaceAll("_", " ")}</li>
          ))}
        </ul>
      </CardContent>
    </Card>
  );
}
