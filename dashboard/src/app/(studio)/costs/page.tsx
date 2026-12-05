import { Suspense } from "react";
import type { Metadata } from "next";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { BarChart } from "@/components/studio/bar-chart";
import { compact, num, usd } from "@/components/studio/format";
import { Empty, LoadError, Meter, PageHeader, Skeleton, Stat, Table, td } from "@/components/studio/page-parts";
import { ApiError, apiGet, attempt } from "@/lib/api";
import type { Costs } from "@/lib/types";

export const metadata: Metadata = { title: "Cost Center" };

export default function CostsPage() {
  return (
    <div className="mx-auto max-w-6xl space-y-6">
      <PageHeader title="Cost Center" description="Estimated model spend from recorded usage (last 30 days), against budgets." />
      <Suspense fallback={<Skeleton className="h-96" />}><Body /></Suspense>
    </div>
  );
}

async function Body() {
  const c = await attempt(apiGet<Costs>("/costs?days=30"));
  if (c instanceof ApiError) return <LoadError error={c} />;
  const today = num(c.spend_today_usd), month = num(c.spend_month_usd);
  return (
    <>
      <div className="grid gap-3 md:grid-cols-2">
        <Stat testId="cost-today" label="Spend today" value={usd(today)}
          hint={<span className="block space-y-1"><span>of {usd(c.org_daily_budget_usd, 2)} daily budget</span><Meter value={today} max={c.org_daily_budget_usd} label="Daily budget used" /></span>} />
        <Stat label="Spend this month" value={usd(month)}
          hint={<span className="block space-y-1"><span>of {usd(c.org_monthly_budget_usd, 2)} monthly budget</span><Meter value={month} max={c.org_monthly_budget_usd} label="Monthly budget used" /></span>} />
      </div>
      <Card>
        <CardHeader><CardTitle className="text-base">Spend per day</CardTitle></CardHeader>
        <CardContent>
          <BarChart title="Spend per day" unit="usd" series={[{ name: "Spend", color: "var(--viz-1)" }]}
            data={c.per_day.map((d) => ({ label: d.day, values: [num(d.cost)] }))} />
        </CardContent>
      </Card>
      <section className="space-y-2">
        <h2 className="font-heading text-lg font-semibold">By model</h2>
        {c.per_model.length === 0 ? <Empty>No model usage recorded yet.</Empty> : (
          <Table head={["Model", "Tier", "Calls", "Input", "Output", "Cache read", "Cost"]} testId="cost-models">
            {c.per_model.map((m) => (
              <tr key={m.model_id + m.tier}><td className={`${td} font-mono text-xs`}>{m.model_id}</td><td className={td}>{m.tier}</td>
                <td className={`${td} tabular-nums`}>{m.calls}{m.failed_calls ? ` (${m.failed_calls} failed)` : ""}</td>
                <td className={`${td} tabular-nums`}>{compact(m.input_tokens)}</td><td className={`${td} tabular-nums`}>{compact(m.output_tokens)}</td>
                <td className={`${td} tabular-nums`}>{compact(m.cache_read_tokens)}</td><td className={`${td} tabular-nums`}>{usd(m.cost)}</td></tr>
            ))}
          </Table>
        )}
      </section>
      <section className="space-y-2">
        <h2 className="font-heading text-lg font-semibold">By agent, against budget</h2>
        <Table head={["Agent", "Today", "Daily budget", "Month", "Monthly budget"]} testId="cost-agents">
          {c.agents.map((a) => (
            <tr key={a.slug}><td className={td}>{a.name}</td>
              <td className={`${td} w-48`}><span className="tabular-nums">{usd(a.spend_today_usd)}</span><Meter value={num(a.spend_today_usd)} max={num(a.daily_budget_usd)} label={`${a.name} daily budget used`} /></td>
              <td className={`${td} tabular-nums`}>{usd(a.daily_budget_usd, 2)}</td>
              <td className={`${td} w-48`}><span className="tabular-nums">{usd(a.spend_month_usd)}</span><Meter value={num(a.spend_month_usd)} max={num(a.monthly_budget_usd)} label={`${a.name} monthly budget used`} /></td>
              <td className={`${td} tabular-nums`}>{usd(a.monthly_budget_usd, 2)}</td></tr>
          ))}
        </Table>
      </section>
    </>
  );
}
