"use client";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { SECTIONS } from "@/lib/nav";
import { cn } from "@/lib/utils";

export function SidebarNav() {
  return <NavList pathname={usePathname()} />;
}

/** Plain list; with pathname null (prerendered shell, before the URL is known) nothing is marked active. */
export function NavList({ pathname }: { pathname: string | null }) {
  return (
    <nav aria-label="Main" className="flex flex-col gap-0.5">
      {SECTIONS.map(({ slug, label, icon: Icon }) => {
        const href = `/${slug}`;
        const active = pathname != null && (slug === "" ? pathname === "/" : pathname.startsWith(href));
        return (
          <Link
            key={label}
            href={href}
            aria-current={active ? "page" : undefined}
            className={cn(
              "flex items-center gap-2.5 rounded-md px-2.5 py-1.5 text-sm text-sidebar-foreground/80 transition-colors",
              "hover:bg-sidebar-accent hover:text-sidebar-accent-foreground",
              active && "bg-sidebar-accent font-medium text-sidebar-accent-foreground",
            )}
          >
            <Icon className="size-4 shrink-0" aria-hidden />
            {label}
          </Link>
        );
      })}
    </nav>
  );
}
