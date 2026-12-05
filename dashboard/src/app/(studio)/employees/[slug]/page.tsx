import { Suspense } from "react";
import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { AgentControls } from "@/components/studio/actions";
import { num, usd, when } from "@/components/studio/format";
import { Empty, LoadError, Meter, Skeleton, StatusBadge, Table, td } from "@/components/studio/page-parts";
import { ApiError, apiGet, attempt } from "@/lib/api";
import { getMe } from "@/lib/me";
import type { AgentDetail } from "@/lib/types";

export const metadata: Metadata = { title: "Employee" };

export default function EmployeePage({ params }: PageProps<"/employees/[slug]">) {
  return (
    <div className="mx-auto max-w-6xl space-y-6">
      <Link href="/employees" className="text-sm text-muted-foreground hover:underline">← Employees</Link>
      <Suspense fallback={<Skeleton className="h-96" />}><Detail params={params} /></Suspense>
    </div>
  );
}

async function Detail({ params }: { params: Promise<{ slug: string }> }) {
  const { slug } = await params;
  const [a, me] = await Promise.all([attempt(apiGet<AgentDetail>(`/agents/${encodeURIComponent(slug)}`)), attempt(getMe())]);
  if (a instanceof ApiError) return a.status === 404 ? notFound() : <LoadError error={a} />;
  const canWrite = !(me instanceof ApiError) && me.can_write;
  return (
    <>
      <div className="flex flex-wrap items-center gap-3">
        <h1 className="font-heading text-2xl font-semibold tracking-tight">{a.name}</h1>
        <StatusBadge status={a.status} />
        <span className="text-sm text-muted-foreground">{a.code} · {a.position}</span>
      </div>
      <p className="max-w-3xl text-sm text-muted-foreground">{a.summary}</p>
      <div className="grid gap-4 md:grid-cols-2">
        <Card>
          <CardHeader><CardTitle className="text-base">Model &amp; limits</CardTitle>
            <CardDescription>Model tier <b>{a.tier}</b> → <span className="font-mono">{a.model_id}</span>{a.model_id_override ? " (override)" : ""}</CardDescription></CardHeader>
          <CardContent className="space-y-3 text-sm">
            <div className="space-y-1"><p>Today {usd(a.spend_today_usd)} of {usd(a.daily_budget_usd, 2)}</p>
              <Meter value={num(a.spend_today_usd)} max={num(a.daily_budget_usd)} label="Daily budget used" /></div>
            <div className="space-y-1"><p>This month {usd(a.spend_month_usd)} of {usd(a.monthly_budget_usd, 2)}</p>
              <Meter value={num(a.spend_month_usd)} max={num(a.monthly_budget_usd)} label="Monthly budget used" /></div>
            <p>Runs today: {a.runs_today} of {a.daily_run_limit} · Open tasks: {a.open_tasks}</p>
            <AgentControls slug={a.slug} status={a.status} daily={num(a.daily_budget_usd)} monthly={num(a.monthly_budget_usd)}
              runLimit={a.daily_run_limit} canWrite={canWrite} />
          </CardContent>
        </Card>
        <Card>
          <CardHeader><CardTitle className="text-base">Role</CardTitle>
            <CardDescription>Telegram: {a.telegram_status ?? "unconfigured"}{a.bot_username ? ` (@${a.bot_username})` : ""}</CardDescription></CardHeader>
          <CardContent className="space-y-2 text-sm">
            <p><span className="text-muted-foreground">Outputs:</span> {a.outputs.join(", ") || "—"}</p>
            <p><span className="text-muted-foreground">Can delegate to:</span> {a.delegate_to.join(", ") || "nobody"}</p>
            <p><span className="text-muted-foreground">Hermes toolsets:</span> {a.hermes_toolsets.join(", ") || "none"}</p>
          </CardContent>
        </Card>
      </div>
      <section className="space-y-2">
        <h2 className="font-heading text-lg font-semibold">Tool permissions</h2>
        {a.permissions.length ? (
          <Table head={["Tool", "Access", "Approval"]}>
            {a.permissions.map((p) => (
              <tr key={p.tool + p.access}><td className={`${td} font-mono text-xs`}>{p.tool}</td><td className={td}>{p.access}</td>
                <td className={td}>{p.requires_approval ? "CEO approval required" : "—"}</td></tr>
            ))}
          </Table>
        ) : <Empty>No tool permissions granted.</Empty>}
      </section>
      <section className="space-y-2">
        <h2 className="font-heading text-lg font-semibold">Schedules</h2>
        {a.schedules.length ? (
          <Table head={["Name", "Cron", "Enabled"]}>
            {a.schedules.map((s) => (
              <tr key={s.id}><td className={td}>{s.name}</td><td className={`${td} font-mono text-xs`}>{s.cron_expression} ({s.timezone})</td>
                <td className={td}>{s.enabled ? "yes" : "no"}</td></tr>
            ))}
          </Table>
        ) : <Empty>No schedules.</Empty>}
      </section>
      <section className="space-y-2">
        <h2 className="font-heading text-lg font-semibold">Recent runs</h2>
        {a.recent_runs.length ? (
          <Table head={["Started", "Runtime", "Status", "Duration", "Task"]}>
            {a.recent_runs.map((r) => (
              <tr key={r.id}><td className={`${td} text-xs`}>{when(r.started_at)}</td><td className={td}>{r.runtime}</td>
                <td className={td}><StatusBadge status={r.status} />{r.error && <p className="text-xs text-destructive">{r.error}</p>}</td>
                <td className={`${td} tabular-nums`}>{r.duration_ms != null ? `${(r.duration_ms / 1000).toFixed(1)} s` : "—"}</td>
                <td className={td}>{r.task_id ? <Link className="font-mono text-xs hover:underline" href={`/tasks/${r.task_id}`}>{r.task_id.slice(0, 8)}</Link> : "—"}</td></tr>
            ))}
          </Table>
        ) : <Empty>No runs recorded yet.</Empty>}
      </section>
      <section className="space-y-2">
        <h2 className="font-heading text-lg font-semibold">System prompt {a.prompt_overridden && <span className="text-sm font-normal text-warning">(overridden in database)</span>}</h2>
        <pre data-testid="system-prompt" className="max-h-[32rem] overflow-auto rounded-lg border bg-card p-4 font-mono text-xs leading-relaxed whitespace-pre-wrap">{a.system_prompt}</pre>
      </section>
    </>
  );
}
