"use client";
import { useState } from "react";

export type BarDatum = { label: string; values: number[] };
type Series = { name: string; color: string };

const fmt = (unit: "usd" | "count", v: number) =>
  unit === "usd"
    ? v.toLocaleString("en-US", { style: "currency", currency: "USD", minimumFractionDigits: v && v < 1 ? 4 : 2, maximumFractionDigits: v && v < 1 ? 4 : 2 })
    : v.toLocaleString("en-US");

/**
 * Stacked vertical bars on one axis. Thin bars with 4px rounded data-ends, 2px surface gap between segments,
 * recessive grid, hover/focus tooltip per bar, legend for 2+ series and a table view for exact values.
 */
export function BarChart({ title, data, series, unit, height = 180 }: { title: string; data: BarDatum[]; series: Series[]; unit: "usd" | "count"; height?: number }) {
  const [active, setActive] = useState<number | null>(null);
  const totals = data.map((d) => d.values.reduce((a, b) => a + b, 0));
  const max = Math.max(...totals, 0);
  const top = max === 0 ? 1 : niceCeil(max);
  const ticks = [0, top / 2, top];
  if (data.length === 0) return <p className="rounded-md border border-dashed px-4 py-8 text-center text-sm text-muted-foreground">No data in this period.</p>;
  return (
    <figure className="space-y-2" aria-label={title}>
      {series.length > 1 && (
        <ul className="flex gap-4 text-xs text-muted-foreground" aria-label="Legend">
          {series.map((s) => <li key={s.name} className="flex items-center gap-1.5"><span className="inline-block size-2.5 rounded-sm" style={{ background: s.color }} />{s.name}</li>)}
        </ul>
      )}
      <div className="relative flex gap-2">
        <div className="flex flex-col justify-between text-right text-[11px] text-muted-foreground tabular-nums" style={{ height }}>
          {[...ticks].reverse().map((t) => <span key={t} className="-translate-y-1/2 first:translate-y-0 last:translate-y-0">{fmt(unit, t)}</span>)}
        </div>
        <div className="relative flex-1">
          <div className="pointer-events-none absolute inset-0 flex flex-col justify-between" aria-hidden>
            {ticks.map((t) => <div key={t} className="border-t border-border/70" />)}
          </div>
          <div className="relative flex items-end gap-[3px]" style={{ height }}>
            {data.map((d, i) => (
              <button key={d.label} type="button" className="group relative flex h-full flex-1 flex-col justify-end outline-none"
                aria-label={`${d.label}: ${series.map((s, j) => `${s.name} ${fmt(unit, d.values[j] ?? 0)}`).join(", ")}`}
                onMouseEnter={() => setActive(i)} onMouseLeave={() => setActive(null)} onFocus={() => setActive(i)} onBlur={() => setActive(null)}>
                <span className="mx-auto flex w-full max-w-6 flex-col-reverse gap-[2px]">
                  {d.values.map((v, j) => v > 0 && (
                    <span key={j} className="block w-full first:rounded-b-none last:rounded-t-[4px]"
                      style={{ height: Math.max(2, (v / top) * height - 2), background: series[j].color, opacity: active == null || active === i ? 1 : 0.55 }} />
                  ))}
                </span>
                {active === i && (
                  <span role="tooltip" className="pointer-events-none absolute bottom-full left-1/2 z-10 mb-1 -translate-x-1/2 rounded-md border bg-popover px-2 py-1 text-left text-xs whitespace-nowrap text-popover-foreground shadow-md">
                    <span className="block font-medium">{d.label}</span>
                    {series.map((s, j) => (
                      <span key={s.name} className="flex items-center gap-1.5"><span className="inline-block size-2 rounded-sm" style={{ background: s.color }} />{s.name} {fmt(unit, d.values[j] ?? 0)}</span>
                    ))}
                  </span>
                )}
              </button>
            ))}
          </div>
          <div className="mt-1 flex justify-between text-[11px] text-muted-foreground"><span>{data[0].label}</span>{data.length > 1 && <span>{data[data.length - 1].label}</span>}</div>
        </div>
      </div>
      <details className="text-xs">
        <summary className="cursor-pointer text-muted-foreground">Table view</summary>
        <table className="mt-2 w-full text-left tabular-nums">
          <thead><tr><th className="py-1 font-medium">Day</th>{series.map((s) => <th key={s.name} className="py-1 font-medium">{s.name}</th>)}</tr></thead>
          <tbody>{data.map((d) => <tr key={d.label} className="border-t"><td className="py-1">{d.label}</td>{d.values.map((v, j) => <td key={j} className="py-1">{fmt(unit, v)}</td>)}</tr>)}</tbody>
        </table>
      </details>
    </figure>
  );
}

function niceCeil(v: number) {
  const exp = Math.pow(10, Math.floor(Math.log10(v)));
  const f = v / exp;
  return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10) * exp;
}
