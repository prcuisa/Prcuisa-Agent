import { cn } from "@/lib/utils";

const STYLES = {
  ok: "bg-success",
  degraded: "bg-warning",
  down: "bg-destructive",
  not_configured: "bg-muted-foreground/40",
} as const;

export function StatusDot({ status }: { status: keyof typeof STYLES }) {
  return <span className={cn("inline-block size-2 rounded-full", STYLES[status])} aria-hidden />;
}

export const STATUS_LABEL: Record<keyof typeof STYLES, string> = {
  ok: "Operational",
  degraded: "Degraded",
  down: "Down",
  not_configured: "Not configured",
};
