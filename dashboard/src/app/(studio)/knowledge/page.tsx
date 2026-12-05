import { Suspense } from "react";
import type { Metadata } from "next";
import Form from "next/form";
import { Button } from "@/components/ui/button";
import { when } from "@/components/studio/format";
import { Empty, LoadError, PageHeader, Skeleton } from "@/components/studio/page-parts";
import { ApiError, apiGet, attempt } from "@/lib/api";
import type { Knowledge } from "@/lib/types";

export const metadata: Metadata = { title: "Knowledge Base" };

export default function KnowledgePage({ searchParams }: PageProps<"/knowledge">) {
  return (
    <div className="mx-auto max-w-6xl space-y-6">
      <PageHeader title="Knowledge Base" description="Company documents and shared memory that agents can retrieve (subject to per-agent grants)." />
      <Form action="/knowledge" className="flex gap-2">
        <input name="q" type="search" maxLength={200} placeholder="Search knowledge" aria-label="Search knowledge"
          className="h-9 w-full max-w-md rounded-md border bg-background px-3 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring" />
        <Button type="submit" variant="outline">Search</Button>
      </Form>
      <Suspense fallback={<Skeleton className="h-96" />}><Results searchParams={searchParams} /></Suspense>
    </div>
  );
}

async function Results({ searchParams }: { searchParams: Promise<Record<string, string | string[] | undefined>> }) {
  const sp = await searchParams;
  const q = typeof sp.q === "string" ? sp.q.slice(0, 200) : "";
  const k = await attempt(apiGet<Knowledge>(`/knowledge${q ? `?q=${encodeURIComponent(q)}` : ""}`));
  if (k instanceof ApiError) return <LoadError error={k} />;
  return (
    <div className="grid gap-6 md:grid-cols-2">
      <section className="space-y-2">
        <h2 className="font-heading text-lg font-semibold">Documents</h2>
        {k.documents.length === 0 ? <Empty>{q ? "No documents match." : "No documents yet."}</Empty> : (
          <ul className="space-y-2">{k.documents.map((d) => (
            <li key={d.id} className="rounded-lg border bg-card p-3 text-sm">
              <p className="font-medium">{d.title} {!d.is_approved && <span className="text-xs text-warning">(not approved)</span>}</p>
              <p className="text-xs text-muted-foreground">{d.category ?? "uncategorized"} · {d.owner_agent ?? "company"} · {when(d.created_at)}</p>
              <p className="mt-1 line-clamp-3 text-muted-foreground">{d.excerpt}</p>
            </li>))}</ul>
        )}
      </section>
      <section className="space-y-2">
        <h2 className="font-heading text-lg font-semibold">Company memory</h2>
        {k.company_memory.length === 0 ? <Empty>{q ? "No memory matches." : "No shared memory yet. Agents write it as they complete tasks."}</Empty> : (
          <ul className="space-y-2">{k.company_memory.map((m) => (
            <li key={m.id} className="rounded-lg border bg-card p-3 text-sm">
              <p className="whitespace-pre-wrap">{m.content}</p>
              <p className="mt-1 text-xs text-muted-foreground">{m.memory_type} · importance {m.importance} · {m.source_agent ?? "—"} · {when(m.created_at)}</p>
            </li>))}</ul>
        )}
      </section>
    </div>
  );
}
