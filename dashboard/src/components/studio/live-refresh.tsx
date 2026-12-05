"use client";
import { useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { cn } from "@/lib/utils";

/** Subscribes to backend change events and re-renders the current page's server data when something changes. */
export function LiveRefresh() {
  const router = useRouter();
  const [state, setState] = useState<"connecting" | "live" | "offline">("connecting");
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    const es = new EventSource("/api/events");
    es.onopen = () => setState("live");
    es.onerror = () => setState(es.readyState === EventSource.CLOSED ? "offline" : "connecting");
    es.addEventListener("change", () => {
      if (timer.current) clearTimeout(timer.current);
      timer.current = setTimeout(() => router.refresh(), 400); // coalesce bursts of events
    });
    return () => {
      es.close();
      if (timer.current) clearTimeout(timer.current);
    };
  }, [router]);

  const label = { connecting: "Connecting", live: "Live", offline: "Offline" }[state];
  return (
    <span className="flex items-center gap-1.5 text-xs text-muted-foreground" data-testid="live-status" data-state={state}>
      <span
        aria-hidden
        className={cn(
          "inline-block size-2 rounded-full",
          state === "live" ? "bg-success" : state === "offline" ? "bg-destructive" : "bg-warning",
        )}
      />
      {label}
    </span>
  );
}
