import { Suspense } from "react";
import type { Metadata } from "next";
import Link from "next/link";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { NewTaskForm } from "@/components/studio/actions";
import { usd, when } from "@/components/studio/format";
import { LoadError, PageHeader, Skeleton } from "@/components/studio/page-parts";
import { ApiError, apiGet, attempt } from "@/lib/api";
import { getMe } from "@/lib/me";
import type { Agent, Overview, Task } from "@/lib/types";
import { BOARD_COLUMNS } from "@/lib/status";
import { cn } from "@/lib/utils";

export const metadata: Metadata = { title: "Tasks" };


export default function TasksPage({ searchParams }: PageProps<"/tasks">) {
  return (
    <div className="mx-auto max-w-[96rem] space-y-6">
      <PageHeader title="Tasks" description="Every task and subtask, by status. Open a task for its history, retry or cancel." />
      <Suspense fallback={<Skeleton className="h-36" />}><Create /></Suspense>
      <Suspense fallback={<Skeleton className="h-96" />}><Board searchParams={searchParams} /></Suspense>
    </div>
  );
}

async function Create() {
  const [me, agents, ov] = await Promise.all([attempt(getMe()), attempt(apiGet<Agent[]>("/agents")), attempt(apiGet<Overview>("/overview"))]);
  if (me instanceof ApiError) return <LoadError error={me} />;
  return (
    <Card size="sm">
      <CardHeader><CardTitle className="text-sm">New task</CardTitle></CardHeader>
      <CardContent>
        <NewTaskForm canWrite={me.can_write} engineRunning={!(ov instanceof ApiError) && ov.task_engine_running}
          agents={agents instanceof ApiError ? [] : agents.map((a) => ({ slug: a.slug, name: a.name }))} />
      </CardContent>
    </Card>
  );
}

async function Board({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const sp = await searchParams;
  const rootsOnly = sp.view !== "all";
  const tasks = await attempt(apiGet<Task[]>(`/tasks${rootsOnly ? "?roots_only=true" : ""}`));
  if (tasks instanceof ApiError) return <LoadError error={tasks} />;
  // Unused enum values (ASSIGNED, REVIEW) get a column only if a task is actually in them.
  const extra = [...new Set(tasks.map((t) => t.status))].filter((s) => !(BOARD_COLUMNS as readonly string[]).includes(s));
  const columns = [...BOARD_COLUMNS, ...extra];
  return (
    <div className="space-y-3">
      <div className="flex gap-1 text-sm" role="tablist" aria-label="Task view">
        {[["roots", "Top-level"], ["all", "All incl. subtasks"]].map(([v, label]) => (
          <Link key={v} href={v === "roots" ? "/tasks" : "/tasks?view=all"} role="tab" aria-selected={(v === "all") !== rootsOnly}
            className={cn("rounded-md px-2.5 py-1", (v === "all") !== rootsOnly ? "bg-muted font-medium" : "text-muted-foreground hover:bg-muted/60")}>{label}</Link>
        ))}
      </div>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4 2xl:grid-cols-6" data-testid="task-board">
        {columns.map((col) => {
          const items = tasks.filter((t) => t.status === col);
          return (
            <section key={col} aria-label={col.replaceAll("_", " ").toLowerCase()} className="flex min-h-40 flex-col gap-2 rounded-lg bg-muted/40 p-2">
              <h2 className="flex items-center justify-between px-1 text-xs font-medium text-muted-foreground">
                <span>{col.replaceAll("_", " ").toLowerCase()}</span><span className="tabular-nums">{items.length}</span>
              </h2>
              {items.map((t) => (
                <Link key={t.id} href={`/tasks/${t.id}`} data-testid="task-card"
                  className="block rounded-md border bg-card p-2.5 text-sm shadow-xs hover:border-brand/50 focus-visible:ring-2 focus-visible:ring-ring">
                  <p className="line-clamp-2 font-medium">{t.title}</p>
                  <p className="mt-1 text-xs text-muted-foreground">
                    {t.agent_name ?? "unassigned"} · {t.status === "IN_PROGRESS" && t.stage === "wait" ? "waiting on subtasks" : t.stage}{t.subtasks ? ` · ${t.subtasks} subtasks` : ""}
                  </p>
                  <p className="mt-0.5 text-xs text-muted-foreground">{when(t.created_at)} · {usd(t.cost_spent_usd)}</p>
                  {t.error && <p className="mt-1 line-clamp-2 text-xs text-destructive">{t.error}</p>}
                </Link>
              ))}
            </section>
          );
        })}
      </div>
    </div>
  );
}
