import { Suspense } from "react";
import type { Metadata } from "next";
import Link from "next/link";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { ApprovalDecision } from "@/components/studio/actions";
import { usd, when } from "@/components/studio/format";
import { Empty, LoadError, PageHeader, Skeleton, StatusBadge, Table, td } from "@/components/studio/page-parts";
import { ApiError, apiGet, attempt } from "@/lib/api";
import { getMe } from "@/lib/me";
import type { Approval } from "@/lib/types";

export const metadata: Metadata = { title: "Approvals" };

export default function ApprovalsPage() {
  return (
    <div className="mx-auto max-w-6xl space-y-6">
      <PageHeader title="Approvals" description="Externally consequential actions wait here for a decision. Each approval is bound to the exact payload (SHA-256) and can be used once." />
      <p className="rounded-md border border-warning/40 bg-warning/10 px-3 py-2 text-sm">
        No action executors are connected yet: approving records the decision but does not run the action.
      </p>
      <Suspense fallback={<Skeleton className="h-96" />}><List /></Suspense>
    </div>
  );
}

function splitByOpen(items: Approval[]) {
  const now = Date.now(); // request time: this is a server component rendered per request
  const pending = items.filter((a) => a.status === "PENDING" && new Date(a.expires_at).getTime() > now);
  return { pending, past: items.filter((a) => !pending.includes(a)) };
}

async function List() {
  const [items, me] = await Promise.all([attempt(apiGet<Approval[]>("/approvals")), attempt(getMe())]);
  if (items instanceof ApiError) return <LoadError error={items} />;
  const canWrite = !(me instanceof ApiError) && me.can_write;
  const { pending, past } = splitByOpen(items);
  return (
    <>
      <section className="space-y-3" aria-label="Pending approvals">
        <h2 className="font-heading text-lg font-semibold">Pending <span className="text-muted-foreground tabular-nums">{pending.length}</span></h2>
        {pending.length === 0 && <Empty>Nothing awaiting a decision.</Empty>}
        <div className="grid gap-3 md:grid-cols-2">
          {pending.map((a) => (
            <Card key={a.id} data-testid="approval-card">
              <CardHeader>
                <CardTitle className="text-base">{a.summary}</CardTitle>
                <CardDescription>
                  {a.agent_name} · <span className="font-mono">{a.action_type}</span> · risk {a.risk_level}
                  {a.estimated_cost_usd != null ? ` · est. ${usd(a.estimated_cost_usd)}` : ""} · expires {when(a.expires_at)}
                </CardDescription>
              </CardHeader>
              <CardContent className="space-y-3">
                <pre className="max-h-48 overflow-auto rounded-md bg-muted/50 p-3 font-mono text-xs whitespace-pre-wrap">{JSON.stringify(a.action_payload, null, 2)}</pre>
                <p className="font-mono text-[11px] break-all text-muted-foreground">sha256 {a.action_hash}</p>
                {a.task_id && <Link href={`/tasks/${a.task_id}`} className="text-xs hover:underline">Open task</Link>}
                <ApprovalDecision id={a.id} canWrite={canWrite} />
              </CardContent>
            </Card>
          ))}
        </div>
      </section>
      <section className="space-y-3" aria-label="Decided approvals">
        <h2 className="font-heading text-lg font-semibold">History</h2>
        {past.length ? (
          <Table head={["Requested", "Agent", "Action", "Summary", "Status", "Decided"]} testId="approval-history">
            {past.map((a) => (
              <tr key={a.id}><td className={`${td} text-xs`}>{when(a.created_at)}</td><td className={td}>{a.agent_name}</td>
                <td className={`${td} font-mono text-xs`}>{a.action_type}</td><td className={td}>{a.summary}{a.decision_note && <p className="text-xs text-muted-foreground">“{a.decision_note}”</p>}</td>
                <td className={td}><StatusBadge status={a.status === "PENDING" ? "EXPIRED" : a.status} /></td><td className={`${td} text-xs`}>{when(a.decided_at)}</td></tr>
            ))}
          </Table>
        ) : <Empty>No decided approvals yet.</Empty>}
      </section>
    </>
  );
}
