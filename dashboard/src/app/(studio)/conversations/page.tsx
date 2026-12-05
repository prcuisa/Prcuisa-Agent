import { Suspense } from "react";
import type { Metadata } from "next";
import Link from "next/link";
import { when } from "@/components/studio/format";
import { Empty, LoadError, PageHeader, Skeleton, Table, td } from "@/components/studio/page-parts";
import { ApiError, apiGet, attempt } from "@/lib/api";
import type { Agent, Session } from "@/lib/types";
import { cn } from "@/lib/utils";

export const metadata: Metadata = { title: "Conversations" };

export default function ConversationsPage({ searchParams }: PageProps<"/conversations">) {
  return (
    <div className="mx-auto max-w-6xl space-y-6">
      <PageHeader title="Conversations" description="Telegram conversations per agent, newest first." />
      <Suspense fallback={<Skeleton className="h-96" />}><List searchParams={searchParams} /></Suspense>
    </div>
  );
}

async function List({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const sp = await searchParams;
  const agent = typeof sp.agent === "string" && /^[a-z][a-z0-9_]{1,31}$/.test(sp.agent) ? sp.agent : null;
  const [sessions, agents] = await Promise.all([
    attempt(apiGet<Session[]>(`/conversations${agent ? `?agent=${agent}` : ""}`)), attempt(apiGet<Agent[]>("/agents")),
  ]);
  if (sessions instanceof ApiError) return <LoadError error={sessions} />;
  return (
    <div className="space-y-3">
      <nav aria-label="Filter by agent" className="flex flex-wrap gap-1 text-sm">
        {[{ slug: null, name: "All" }, ...(agents instanceof ApiError ? [] : agents)].map((a) => (
          <Link key={a.slug ?? "all"} href={a.slug ? `/conversations?agent=${a.slug}` : "/conversations"} aria-current={agent === a.slug ? "page" : undefined}
            className={cn("rounded-md px-2.5 py-1", agent === a.slug ? "bg-muted font-medium" : "text-muted-foreground hover:bg-muted/60")}>{a.name}</Link>
        ))}
      </nav>
      {sessions.length === 0 ? <Empty>No conversations yet. They appear once an agent&apos;s Telegram bot receives messages.</Empty> : (
        <Table head={["Agent", "Channel", "Chat", "Messages", "Started", "Last message"]} testId="sessions-table">
          {sessions.map((s) => (
            <tr key={s.id}>
              <td className={td}><Link href={`/conversations/${s.id}`} className="font-medium hover:underline">{s.agent_name}</Link></td>
              <td className={td}>{s.channel}</td><td className={`${td} font-mono text-xs`}>{s.external_chat_id}</td>
              <td className={`${td} tabular-nums`}>{s.messages}</td><td className={`${td} text-xs`}>{when(s.started_at)}</td>
              <td className={`${td} text-xs`}>{when(s.last_message_at)}</td>
            </tr>
          ))}
        </Table>
      )}
    </div>
  );
}
