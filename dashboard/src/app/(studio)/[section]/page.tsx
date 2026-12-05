import { Suspense } from "react";
import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { Badge } from "@/components/ui/badge";
import { Card, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { getCurrentUser } from "@/lib/dal";
import { SECTIONS } from "@/lib/nav";

export function generateStaticParams() {
  return SECTIONS.filter((s) => s.slug).map((s) => ({ section: s.slug }));
}

export async function generateMetadata({ params }: PageProps<"/[section]">): Promise<Metadata> {
  const { section } = await params;
  return { title: SECTIONS.find((s) => s.slug === section)?.label ?? "Not found" };
}

export default async function SectionPage({ params }: PageProps<"/[section]">) {
  const { section } = await params;
  const meta = SECTIONS.find((s) => s.slug === section && s.slug !== "");
  if (!meta) notFound();
  return (
    <div className="mx-auto max-w-6xl space-y-6">
      <div className="flex items-center gap-3">
        <h1 className="font-heading text-2xl font-semibold tracking-tight">{meta.label}</h1>
        <Badge variant="outline">Phase {meta.phase}</Badge>
      </div>
      <Suspense fallback={null}>
        <Gate />
      </Suspense>
      <Card>
        <CardHeader>
          <CardTitle className="text-base">Not built yet</CardTitle>
          <CardDescription>{meta.description} This section is scheduled for Phase {meta.phase} and will only display data read from the backend.</CardDescription>
        </CardHeader>
      </Card>
    </div>
  );
}

async function Gate() {
  await getCurrentUser();
  return null;
}
