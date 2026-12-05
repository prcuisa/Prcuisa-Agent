import type { ReactNode } from "react";
import { AlertTriangle } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Card, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { ApiError } from "@/lib/api";
import { cn } from "@/lib/utils";

export function PageHeader({ title, description, children }: { title: string; description?: string; children?: ReactNode }) {
  return (
    <div className="flex flex-wrap items-end justify-between gap-3">
      <div>
        <h1 className="font-heading text-2xl font-semibold tracking-tight">{title}</h1>
        {description && <p className="text-sm text-muted-foreground">{description}</p>}
      </div>
      {children}
    </div>
  );
}

export function LoadError({ error }: { error: unknown }) {
  const msg =
    error instanceof ApiError
      ? error.status === 403
        ? "Your account is not a member of this organization, or lacks the required role."
        : error.message
      : "Unexpected error while loading data.";
  return (
    <Card className="ring-destructive/40" role="alert">
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-base"><AlertTriangle className="size-4 text-destructive" /> Could not load</CardTitle>
        <CardDescription>{msg}</CardDescription>
      </CardHeader>
    </Card>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="rounded-md border border-dashed px-4 py-8 text-center text-sm text-muted-foreground">{children}</p>;
}

export function Skeleton({ className }: { className?: string }) {
  return <div className={cn("animate-pulse rounded-xl bg-muted", className ?? "h-48")} />;
}

const TONE: Record<string, string> = {
  COMPLETED: "bg-success/12 text-success", APPROVED: "bg-success/12 text-success", succeeded: "bg-success/12 text-success",
  connected: "bg-success/12 text-success", idle: "bg-muted text-muted-foreground",
  IN_PROGRESS: "bg-brand/12 text-brand", ASSIGNED: "bg-violet/12 text-violet", REVIEW: "bg-violet/12 text-violet", busy: "bg-brand/12 text-brand", running: "bg-brand/12 text-brand",
  QUEUED: "bg-violet/12 text-violet", PENDING: "bg-warning/12 text-warning",
  BLOCKED: "bg-warning/12 text-warning", paused: "bg-warning/12 text-warning", NEEDS_APPROVAL: "bg-warning/12 text-warning",
  FAILED: "bg-destructive/12 text-destructive", failed: "bg-destructive/12 text-destructive", error: "bg-destructive/12 text-destructive",
  REJECTED: "bg-destructive/12 text-destructive", CANCELLED: "bg-muted text-muted-foreground", EXPIRED: "bg-muted text-muted-foreground",
};

export function StatusBadge({ status }: { status: string | null | undefined }) {
  const s = status ?? "unknown";
  return <Badge className={cn("font-mono text-[11px] uppercase", TONE[s] ?? "bg-muted text-muted-foreground")}>{s.replaceAll("_", " ").toLowerCase()}</Badge>;
}

export function Stat({ label, value, hint, testId }: { label: string; value: ReactNode; hint?: ReactNode; testId?: string }) {
  return (
    <Card size="sm">
      <div className="px-3" data-testid={testId}>
        <p className="text-xs text-muted-foreground">{label}</p>
        <p className="mt-1 font-heading text-2xl font-semibold tabular-nums">{value}</p>
        {hint && <p className="mt-0.5 text-xs text-muted-foreground">{hint}</p>}
      </div>
    </Card>
  );
}

export function Meter({ value, max, label }: { value: number; max: number; label: string }) {
  const pct = max > 0 ? Math.min(100, (value / max) * 100) : 0;
  const tone = pct >= 90 ? "bg-destructive" : pct >= 70 ? "bg-warning" : "bg-brand";
  const track = pct >= 90 ? "bg-destructive/15" : pct >= 70 ? "bg-warning/15" : "bg-brand/15";
  return (
    <div role="meter" aria-label={label} aria-valuemin={0} aria-valuemax={max} aria-valuenow={value} className={cn("h-2 w-full overflow-hidden rounded-full", track)}>
      <div className={cn("h-full rounded-full", tone)} style={{ width: `${pct}%` }} />
    </div>
  );
}

export function Table({ head, children, testId }: { head: string[]; children: ReactNode; testId?: string }) {
  return (
    <div className="overflow-x-auto rounded-lg border bg-card">
      <table className="w-full text-sm" data-testid={testId}>
        <thead className="border-b bg-muted/40 text-left text-xs text-muted-foreground">
          <tr>{head.map((h) => <th key={h} scope="col" className="px-3 py-2 font-medium">{h}</th>)}</tr>
        </thead>
        <tbody className="divide-y">{children}</tbody>
      </table>
    </div>
  );
}

export const td = "px-3 py-2 align-top";
