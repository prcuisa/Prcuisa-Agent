import { Suspense } from "react";
import type { Metadata } from "next";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { STATUS_LABEL, StatusDot } from "@/components/status-dot";
import { fetchHealth } from "@/lib/api";
import { getCurrentUser } from "@/lib/dal";

export const metadata: Metadata = { title: "Overview" };

export default function OverviewPage() {
  return (
    <div className="mx-auto max-w-6xl space-y-6">
      <div>
        <h1 className="font-heading text-2xl font-semibold tracking-tight">Overview</h1>
        <p className="text-sm text-muted-foreground">Live status of the PRCUISA AI Workforce.</p>
      </div>
      <Suspense fallback={<Card className="h-48 animate-pulse" />}>
        <SystemStatus />
      </Suspense>
      <Card>
        <CardHeader>
          <CardTitle className="text-base">Workforce metrics</CardTitle>
          <CardDescription>
            Agent, task, approval and spend figures appear here once the task engine and usage accounting are
            connected (Phase 4–5). Nothing is shown until it comes from real records.
          </CardDescription>
        </CardHeader>
      </Card>
    </div>
  );
}

async function SystemStatus() {
  await getCurrentUser(); // authoritative auth check before any data is rendered
  const report = await fetchHealth();
  if ("error" in report) {
    return (
      <Card className="border-destructive/40">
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
        <CardDescription>Reported by the API health endpoint at request time.</CardDescription>
      </CardHeader>
      <CardContent>
        <ul className="divide-y rounded-md border">
          {report.components.map((c) => (
            <li key={c.name} className="flex flex-wrap items-center justify-between gap-2 px-3 py-2.5 text-sm">
              <span className="flex items-center gap-2 font-medium">
                <StatusDot status={c.status} />
                {c.name.replace("_", " ")}
              </span>
              <span className="text-muted-foreground">
                {STATUS_LABEL[c.status]}
                {c.detail ? ` · ${c.detail}` : ""}
                {c.latency_ms != null ? ` · ${c.latency_ms} ms` : ""}
              </span>
            </li>
          ))}
        </ul>
      </CardContent>
    </Card>
  );
}
