/* Watchlists and the day's change (display only). */
import type { Bar } from "../api/types";
import { D } from "./num";

export const LISTS = ["All", "List 1", "List 2", "List 3"] as const;
export type Lists = string[][]; // the three personal lists, in order

/** Close of the last daily bar before today (UTC): what today's change is measured from. */
export function previousClose(bars: Bar[], nowMs: number): string | null {
  const today = Math.floor(nowMs / 86_400_000) * 86_400;
  for (let i = bars.length - 1; i >= 0; i--) if (bars[i].t < today) return bars[i].c;
  return null;
}

export function dayChange(price: string | undefined, ref: string | null | undefined, digits: number) {
  if (!price || !ref || D(ref).lte(0)) return null;
  const diff = D(price).minus(ref);
  const sign = diff.gt(0) ? "+" : "";
  return {
    diff: sign + diff.toFixed(digits),
    percent: sign + diff.div(ref).times(100).toFixed(2) + "%",
    dir: diff.gt(0) ? 1 : diff.lt(0) ? -1 : 0,
  };
}

/** The symbols to show: the chosen list, or every tradable symbol that matches the search. */
export function visibleSymbols(all: string[], lists: Lists, active: number, search: string,
                               describe: (s: string) => string): string[] {
  const q = search.trim().toLowerCase();
  if (q) return all.filter((s) => s.toLowerCase().includes(q) || describe(s).toLowerCase().includes(q));
  return active === 0 ? all : (lists[active - 1] ?? []).filter((s) => all.includes(s));
}

export function toggle(lists: Lists, index: number, symbol: string): Lists {
  return lists.map((l, i) => (i !== index ? l : l.includes(symbol) ? l.filter((s) => s !== symbol) : [...l, symbol]));
}

/** Whatever was stored, return exactly three clean lists. */
export function cleanLists(value: unknown): Lists {
  const v: unknown[] = Array.isArray(value) ? value : [];
  return [0, 1, 2].map((i) => {
    const list = v[i];
    return Array.isArray(list) ? list.filter((s): s is string => typeof s === "string") : [];
  });
}
