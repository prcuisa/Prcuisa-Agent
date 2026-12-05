import { Suspense } from "react";
import type { Metadata } from "next";
import Link from "next/link";
import { usd, when } from "@/components/studio/format";
import { LoadError, PageHeader, Skeleton, StatusBadge, Table, td } from "@/components/studio/page-parts";
import { ApiError, apiGet, attempt } from "@/lib/api";
import type { Agent } from "@/lib/types";

export const metadata: Metadata = { title: "Employees" };

export default function EmployeesPage() {
  return (
    <div className="mx-auto max-w-6xl space-y-6">
      <PageHeader title="Employees" description="The ten AI employees: status, model, spend, workload and Telegram connection." />
      <Suspense fallback={<Skeleton className="h-96" />}><List /></Suspense>
    </div>
  );
}

async function List() {
  const agents = await attempt(apiGet<Agent[]>("/agents"));
  if (agents instanceof ApiError) return <LoadError error={agents} />;
  return (
    <Table testId="agents-table" head={["Employee", "Status", "Model", "Telegram", "Open tasks", "Runs today", "Spend today", "Last active"]}>
      {agents.map((a) => (
        <tr key={a.slug}>
          <td className={td}>
            <Link href={`/employees/${a.slug}`} className="font-medium hover:underline">{a.name}</Link>
            <p className="text-xs text-muted-foreground">{a.code} · {a.position}</p>
          </td>
          <td className={td}><StatusBadge status={a.status} /></td>
          <td className={td}><span className="font-mono text-xs">{a.model_id}</span><p className="text-xs text-muted-foreground">{a.tier}</p></td>
          <td className={td}><StatusBadge status={a.telegram_status ?? "unconfigured"} />{a.bot_username && <p className="text-xs text-muted-foreground">@{a.bot_username}</p>}</td>
          <td className={`${td} tabular-nums`}>{a.open_tasks}</td>
          <td className={`${td} tabular-nums`}>{a.runs_today} / {a.daily_run_limit}</td>
          <td className={`${td} tabular-nums`}>{usd(a.spend_today_usd)} <span className="text-xs text-muted-foreground">/ {usd(a.daily_budget_usd, 2)}</span></td>
          <td className={`${td} text-xs text-muted-foreground`}>{when(a.last_active_at)}</td>
        </tr>
      ))}
    </Table>
  );
}
