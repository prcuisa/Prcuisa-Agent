import { Suspense } from "react";
import type { Metadata } from "next";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { STATUS_LABEL, StatusDot } from "@/components/status-dot";
import { when } from "@/components/studio/format";
import { Empty, LoadError, PageHeader, Skeleton, Table, td } from "@/components/studio/page-parts";
import { ApiError, apiGet, attempt, fetchHealth } from "@/lib/api";
import { getCurrentUser } from "@/lib/dal";
import type { Alert, Alerts } from "@/lib/types";

export const metadata: Metadata = { title: "System Health" };

export default function HealthPage() {
  return (
    <div className="mx-auto max-w-6xl space-y-6">
      <PageHeader title="System Health" description="Each dependency is checked by the API when this page loads. Alerts are evaluated by the worker every minute." />
      <Suspense fallback={<Skeleton />}><Report /></Suspense>
      <Suspense fallback={<Skeleton />}><AlertList /></Suspense>
    </div>
  );
}

async function Report() {
  await getCurrentUser();
  const report = await fetchHealth();
  if ("error" in report) {
    return <Card className="ring-destructive/40"><CardHeader><CardTitle className="flex items-center gap-2 text-base"><StatusDot status="down" /> Backend API unreachable</CardTitle><CardDescription>{report.error}</CardDescription></CardHeader></Card>;
  }
  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-base"><StatusDot status={report.status} /> Overall: {STATUS_LABEL[report.status]}</CardTitle>
        <CardDescription>Host resource metrics (CPU, memory, disk) are watched on the VPS itself; see the operations runbook.</CardDescription>
      </CardHeader>
      <CardContent>
        <ul className="divide-y rounded-md border" data-testid="health-list">
          {report.components.map((c) => (
            <li key={c.name} className="flex flex-wrap items-center justify-between gap-2 px-3 py-2.5 text-sm">
              <span className="flex items-center gap-2 font-medium"><StatusDot status={c.status} />{c.name.replaceAll("_", " ")}</span>
              <span className="text-muted-foreground">
                {STATUS_LABEL[c.status]}{c.detail ? ` · ${c.detail}` : ""}{c.latency_ms != null ? ` · ${c.latency_ms} ms` : ""}
              </span>
            </li>
          ))}
        </ul>
      </CardContent>
    </Card>
  );
}

function AlertRows({ alerts, resolved }: { alerts: Alert[]; resolved?: boolean }) {
  return (
    <>
      {alerts.map((a) => (
        <tr key={a.id}>
          <td className={td}>
            <span className="flex items-center gap-2 font-medium">
              <StatusDot status={a.severity === "critical" ? "down" : "degraded"} />
              {a.severity === "critical" ? "Critical" : "Warning"}
            </span>
          </td>
          <td className={`${td} font-mono text-xs`}>{a.key}</td>
          <td className={td}>{a.message}</td>
          <td className={`${td} whitespace-nowrap text-muted-foreground`}>
            {resolved ? `resolved ${when(a.resolved_at)}` : `since ${when(a.first_seen_at)}`}
          </td>
          <td className={`${td} whitespace-nowrap text-muted-foreground`}>{a.notified_at ? `CEO told ${when(a.notified_at)}` : "not sent"}</td>
        </tr>
      ))}
    </>
  );
}

async function AlertList() {
  const r = await attempt(apiGet<Alerts>("/alerts"));
  if (r instanceof ApiError) return <LoadError error={r} />;
  const head = ["Severity", "Alert", "Detail", "When", "Notification"];
  return (
    <div className="space-y-6">
      <section className="space-y-2">
        <h2 className="text-sm font-semibold">Open alerts</h2>
        {r.open.length === 0
          ? <Empty>No open alerts. Thresholds are set with the ALERT_* environment variables.</Empty>
          : <Table head={head} testId="alerts-open"><AlertRows alerts={r.open} /></Table>}
      </section>
      {r.recent.length > 0 && (
        <section className="space-y-2">
          <h2 className="text-sm font-semibold">Recently resolved</h2>
          <Table head={head} testId="alerts-resolved"><AlertRows alerts={r.recent} resolved /></Table>
        </section>
      )}
    </div>
  );
}
