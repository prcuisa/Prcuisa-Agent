import { Suspense } from "react";
import { NavList, SidebarNav } from "@/components/shell/sidebar-nav";
import { ThemeToggle } from "@/components/shell/theme-toggle";
import { UserBadge } from "@/components/shell/user-badge";
import { LiveRefresh } from "@/components/studio/live-refresh";

export default function StudioLayout({ children }: LayoutProps<"/">) {
  return (
    <div className="flex min-h-screen">
      <aside className="sticky top-0 hidden h-screen w-60 shrink-0 flex-col border-r border-sidebar-border bg-sidebar px-3 py-4 md:flex">
        <div className="mb-6 px-2.5">
          <p className="font-heading text-[15px] font-semibold tracking-tight">
            PRCUISA <span className="text-brand">Agent Studio</span>
          </p>
          <p className="text-xs text-muted-foreground">AI Workforce</p>
        </div>
        <Suspense fallback={<NavList pathname={null} />}>
          <SidebarNav />
        </Suspense>
      </aside>
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-10 flex h-14 items-center justify-between border-b bg-background/95 px-4 md:px-6">
          <p className="font-heading text-sm font-semibold md:hidden">PRCUISA Agent Studio</p>
          <div className="hidden md:block" />
          <div className="flex items-center gap-3">
            <LiveRefresh />
            <Suspense fallback={<span className="h-4 w-32 animate-pulse rounded bg-muted" />}>
              <UserBadge />
            </Suspense>
            <ThemeToggle />
          </div>
        </header>
        <main className="flex-1 px-4 py-6 md:px-8">{children}</main>
      </div>
    </div>
  );
}
