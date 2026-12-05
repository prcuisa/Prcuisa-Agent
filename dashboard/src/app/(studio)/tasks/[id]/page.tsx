import { Suspense } from "react";
import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { TaskActions } from "@/components/studio/actions";
import { usd, when } from "@/components/studio/format";
import { Empty, LoadError, Skeleton, StatusBadge, Table, td } from "@/components/studio/page-parts";
import { ApiError, apiGet, attempt } from "@/lib/api";
import { getMe } from "@/lib/me";
import type { TaskDetail } from "@/lib/types";

export const metadata: Metadata = { title: "Task" };
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export default function TaskPage({ params }: PageProps<"/tasks/[id]">) {
  return (
    <div className="mx-auto max-w-6xl space-y-6">
      <Link href="/tasks" className="text-sm text-muted-foreground hover:underline">← Tasks</Link>
      <Suspense fallback={<Skeleton className="h-96" />}><Detail params={params} /></Suspense>
    </div>
  );
}

function Json({ value }: { value: unknown }) {
  if (value == null || (typeof value === "object" && Object.keys(value as object).length === 0)) return <p className="text-sm text-muted-foreground">—</p>;
  return <pre className="max-h-80 overflow-auto rounded-md bg-muted/50 p-3 font-mono text-xs whitespace-pre-wrap">{JSON.stringify(value, null, 2)}</pre>;
}

async function Detail({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  if (!UUID.test(id)) notFound();
  const [t, me] = await Promise.all([attempt(apiGet<TaskDetail>(`/tasks/${id}`)), attempt(getMe())]);
  if (t instanceof ApiError) return t.status === 404 ? notFound() : <LoadError error={t} />;
  const canWrite = !(me instanceof ApiError) && me.can_write;
  return (
    <>
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="space-y-1">
          <h1 className="font-heading text-2xl font-semibold tracking-tight" data-testid="task-title">{t.title}</h1>
          <div className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
            <span data-testid="task-status"><StatusBadge status={t.status} /></span>
            <span>stage {t.stage}</span><span>· {t.agent_name ?? "unassigned"}</span><span>· priority {t.priority}</span>
            {t.channel && <span>· via {t.channel}</span>}
          </div>
          {t.parent_task_id && <p className="text-sm">Subtask of <Link className="font-mono hover:underline" href={`/tasks/${t.parent_task_id}`}>{t.parent_task_id.slice(0, 8)}</Link></p>}
        </div>
        <TaskActions id={t.id} status={t.status} canWrite={canWrite} />
      </div>
      {t.error && <p role="alert" className="rounded-md border border-destructive/40 bg-destructive/10 px-3 py-2 text-sm">{t.error}</p>}
      <div className="grid gap-4 md:grid-cols-3">
        <Card size="sm"><CardContent className="text-sm"><p className="text-xs text-muted-foreground">Cost</p>
          <p className="tabular-nums">{usd(t.cost_spent_usd)}{t.cost_limit_usd != null ? ` of ${usd(t.cost_limit_usd, 2)}` : ""}</p></CardContent></Card>
        <Card size="sm"><CardContent className="text-sm"><p className="text-xs text-muted-foreground">Attempts</p>
          <p className="tabular-nums">{t.execution_count} runs · {t.retry_count} of {t.max_retries} retries</p></CardContent></Card>
        <Card size="sm"><CardContent className="text-sm"><p className="text-xs text-muted-foreground">Timing</p>
          <p>Created {when(t.created_at)}{t.completed_at ? ` · finished ${when(t.completed_at)}` : ""}</p></CardContent></Card>
      </div>
      <Card><CardHeader><CardTitle className="text-base">Request</CardTitle></CardHeader>
        <CardContent><p className="text-sm whitespace-pre-wrap">{t.description}</p></CardContent></Card>
      <Card><CardHeader><CardTitle className="text-base">Output</CardTitle></CardHeader><CardContent><Json value={t.output_payload} /></CardContent></Card>
      <section className="space-y-2">
        <h2 className="font-heading text-lg font-semibold">Subtasks</h2>
        {t.children.length ? (
          <Table head={["Task", "Agent", "Status", "Cost"]}>
            {t.children.map((c) => (
              <tr key={c.id}><td className={td}><Link className="hover:underline" href={`/tasks/${c.id}`}>{c.title}</Link></td>
                <td className={td}>{c.agent_name}</td><td className={td}><StatusBadge status={c.status} /></td>
                <td className={`${td} tabular-nums`}>{usd(c.cost_spent_usd)}</td></tr>
            ))}
          </Table>
        ) : <Empty>No subtasks.</Empty>}
      </section>
      {t.approvals.length > 0 && (
        <section className="space-y-2">
          <h2 className="font-heading text-lg font-semibold">Approvals</h2>
          <Table head={["Action", "Summary", "Status"]}>
            {t.approvals.map((a) => (
              <tr key={a.id}><td className={`${td} font-mono text-xs`}>{a.action_type}</td><td className={td}>{a.summary}</td>
                <td className={td}><StatusBadge status={a.status} /></td></tr>
            ))}
          </Table>
        </section>
      )}
      <section className="space-y-2">
        <h2 className="font-heading text-lg font-semibold">Execution history</h2>
        <ol className="space-y-1.5 border-l pl-4" data-testid="task-events">
          {t.events.map((e, i) => (
            <li key={i} className="text-sm">
              <span className="text-xs text-muted-foreground">{when(e.created_at)}</span>{" "}
              <span className="font-medium">{e.event_type}</span>
              {e.to_status && <span className="text-muted-foreground"> {e.from_status ?? "—"} → {e.to_status}</span>}
              <span className="text-xs text-muted-foreground"> · {e.actor_type}</span>
            </li>
          ))}
        </ol>
      </section>
    </>
  );
}
