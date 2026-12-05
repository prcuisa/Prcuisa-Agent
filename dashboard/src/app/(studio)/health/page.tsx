import { Suspense } from "react";
import type { Metadata } from "next";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { STATUS_LABEL, StatusDot } from "@/components/status-dot";
import { PageHeader, Skeleton } from "@/components/studio/page-parts";
import { fetchHealth } from "@/lib/api";
import { getCurrentUser } from "@/lib/dal";

export const metadata: Metadata = { title: "System Health" };

export default function HealthPage() {
  return (
    <div className="mx-auto max-w-6xl space-y-6">
      <PageHeader title="System Health" description="Each dependency is checked by the API when this page loads." />
      <Suspense fallback={<Skeleton />}><Report /></Suspense>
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
        <CardDescription>VPS resource metrics are not collected yet; they arrive with deployment monitoring (Phase 6).</CardDescription>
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
