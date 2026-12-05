import { Suspense } from "react";
import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { when } from "@/components/studio/format";
import { Empty, LoadError, Skeleton } from "@/components/studio/page-parts";
import { ApiError, apiGet, attempt } from "@/lib/api";
import type { Message } from "@/lib/types";
import { cn } from "@/lib/utils";

export const metadata: Metadata = { title: "Conversation" };
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export default function ConversationPage({ params }: PageProps<"/conversations/[id]">) {
  return (
    <div className="mx-auto max-w-3xl space-y-6">
      <Link href="/conversations" className="text-sm text-muted-foreground hover:underline">← Conversations</Link>
      <Suspense fallback={<Skeleton className="h-96" />}><Thread params={params} /></Suspense>
    </div>
  );
}

async function Thread({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  if (!UUID.test(id)) notFound();
  const msgs = await attempt(apiGet<Message[]>(`/conversations/${id}`));
  if (msgs instanceof ApiError) return msgs.status === 404 ? notFound() : <LoadError error={msgs} />;
  if (msgs.length === 0) return <Empty>This conversation has no messages.</Empty>;
  return (
    <ol className="space-y-3" data-testid="messages">
      {msgs.map((m) => (
        <li key={m.id} className={cn("max-w-[85%] rounded-lg border px-3 py-2 text-sm", m.role === "user" ? "ml-auto bg-accent" : "bg-card")}>
          <p className="whitespace-pre-wrap">{m.content}</p>
          <p className="mt-1 text-[11px] text-muted-foreground">{m.role} · {when(m.created_at)}
            {m.task_id && <> · <Link className="hover:underline" href={`/tasks/${m.task_id}`}>task</Link></>}</p>
        </li>
      ))}
    </ol>
  );
}
