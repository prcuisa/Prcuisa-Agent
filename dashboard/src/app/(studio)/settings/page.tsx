import { Suspense } from "react";
import type { Metadata } from "next";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { usd, when } from "@/components/studio/format";
import { LoadError, PageHeader, Skeleton, Table, td } from "@/components/studio/page-parts";
import { ApiError, apiGet, attempt } from "@/lib/api";
import { getMe } from "@/lib/me";
import type { AuditEntry, SettingsView } from "@/lib/types";

export const metadata: Metadata = { title: "Settings" };

export default function SettingsPage() {
  return (
    <div className="mx-auto max-w-6xl space-y-6">
      <PageHeader title="Settings" description="Organization, members, model tiers, budgets and security. Values come from the backend configuration." />
      <Suspense fallback={<Skeleton className="h-96" />}><Body /></Suspense>
    </div>
  );
}

const Row = ({ k, v }: { k: string; v: React.ReactNode }) => (
  <div className="flex justify-between gap-4 py-1.5 text-sm"><dt className="text-muted-foreground">{k}</dt><dd className="text-right">{v}</dd></div>
);

async function Body() {
  const [s, me] = await Promise.all([attempt(apiGet<SettingsView>("/settings")), attempt(getMe())]);
  if (s instanceof ApiError) return <LoadError error={s} />;
  const admin = !(me instanceof ApiError) && (me.role === "owner" || me.role === "admin");
  const audit = admin ? await attempt(apiGet<AuditEntry[]>("/audit")) : null;
  return (
    <>
      <div className="grid gap-4 md:grid-cols-3">
        <Card><CardHeader><CardTitle className="text-base">Organization</CardTitle></CardHeader><CardContent><dl className="divide-y">
          <Row k="Name" v={s.organization.name} /><Row k="Slug" v={s.organization.slug} /><Row k="Timezone" v={s.organization.timezone} />
          {!(me instanceof ApiError) && <Row k="Your role" v={<span data-testid="my-role">{me.role}{me.mfa ? " · MFA" : ""}</span>} />}
        </dl></CardContent></Card>
        <Card><CardHeader><CardTitle className="text-base">Model tiers</CardTitle></CardHeader><CardContent><dl className="divide-y">
          {Object.entries(s.model_tiers).map(([tier, model]) => <Row key={tier} k={tier} v={<span className="font-mono text-xs">{model} · effort {s.effort[tier]}</span>} />)}
        </dl></CardContent></Card>
        <Card><CardHeader><CardTitle className="text-base">Budgets &amp; security</CardTitle></CardHeader><CardContent><dl className="divide-y">
          <Row k="Org daily" v={usd(s.budgets.org_daily_usd, 2)} /><Row k="Org monthly" v={usd(s.budgets.org_monthly_usd, 2)} />
          <Row k="Per task tree" v={usd(s.budgets.task_tree_usd, 2)} /><Row k="Per subtask" v={usd(s.budgets.subtask_usd, 2)} />
          <Row k="MFA for writes" v={s.security.require_mfa_for_writes ? "required" : "off"} />
          <Row k="Hermes workspace tools" v={s.security.hermes_workspace_tools ? "enabled" : "disabled"} />
          <Row k="Telegram CEO id" v={s.security.telegram_ceo_configured ? "configured" : "not set"} />
        </dl></CardContent></Card>
      </div>
      <section className="space-y-2">
        <h2 className="font-heading text-lg font-semibold">Members</h2>
        <Table head={["Email", "Name", "Role", "Telegram", "Since"]} testId="members-table">
          {s.members.map((m) => (
            <tr key={m.id}><td className={td}>{m.email}</td><td className={td}>{m.display_name}</td><td className={td}>{m.role}</td>
              <td className={td}>{m.telegram_user_id ? "linked" : "—"}</td><td className={`${td} text-xs`}>{when(m.created_at)}</td></tr>
          ))}
        </Table>
        <p className="text-xs text-muted-foreground">Members are managed in Supabase (organization_members). Inviting from the dashboard is not available yet.</p>
      </section>
      {audit && (
        <section className="space-y-2">
          <h2 className="font-heading text-lg font-semibold">Audit log</h2>
          {audit instanceof ApiError ? <LoadError error={audit} /> : (
            <Table head={["When", "Actor", "Action", "Result", "Target"]} testId="audit-table">
              {audit.map((e, i) => (
                <tr key={i}><td className={`${td} text-xs`}>{when(e.created_at)}</td><td className={td}>{e.actor_type}</td>
                  <td className={`${td} font-mono text-xs`}>{e.action}</td><td className={td}>{e.result}</td>
                  <td className={`${td} font-mono text-xs`}>{e.target_type}{e.target_id ? ` ${e.target_id.slice(0, 12)}` : ""}</td></tr>
              ))}
            </Table>
          )}
        </section>
      )}
    </>
  );
}
