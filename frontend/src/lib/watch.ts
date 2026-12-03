/* Watchlists and the day's change (display only). */
import type { Bar } from "../api/types";
import { D } from "./num";

export const LISTS = ["Market", "List 1", "List 2", "List 3"] as const;
export type Lists = string[][]; // the three personal lists, in order

/** The first list holds every tradable symbol unless the user removed it, so a newly added
 *  symbol appears by itself. `order` is the user's arrangement; unknown symbols follow it. */
export interface Main { hidden: string[]; order: string[] }
export interface Watchlists { main: Main; lists: Lists }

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

/** The symbols of a list (0 = the first one) that the account can trade, in the user's order. */
export function members(all: string[], w: Watchlists, active: number): string[] {
  if (active > 0) return (w.lists[active - 1] ?? []).filter((s) => all.includes(s));
  const arranged = w.main.order.filter((s) => all.includes(s));
  return [...arranged, ...all.filter((s) => !arranged.includes(s))].filter((s) => !w.main.hidden.includes(s));
}

/** What to show: the chosen list, or every tradable symbol that matches the search. */
export function visibleSymbols(all: string[], w: Watchlists, active: number, search: string,
                               describe: (s: string) => string): string[] {
  const q = search.trim().toLowerCase();
  if (q) return all.filter((s) => s.toLowerCase().includes(q) || describe(s).toLowerCase().includes(q));
  return members(all, w, active);
}

const withList = (w: Watchlists, active: number, change: (l: string[]) => string[]): Watchlists =>
  ({ ...w, lists: w.lists.map((l, i) => (i === active - 1 ? change(l) : l)) });

/** Add a symbol to the end of a list. */
export function add(w: Watchlists, active: number, symbol: string): Watchlists {
  if (active > 0) return withList(w, active, (l) => (l.includes(symbol) ? l : [...l, symbol]));
  return { ...w, main: { hidden: w.main.hidden.filter((s) => s !== symbol), order: [...w.main.order.filter((s) => s !== symbol)] } };
}

export function remove(w: Watchlists, active: number, symbol: string): Watchlists {
  if (active > 0) return withList(w, active, (l) => l.filter((s) => s !== symbol));
  return w.main.hidden.includes(symbol) ? w : { ...w, main: { ...w.main, hidden: [...w.main.hidden, symbol] } };
}

/** Empty the list: a personal list loses every symbol; the first list hides every symbol (Reset brings them back). */
export function clear(all: string[], w: Watchlists, active: number): Watchlists {
  if (active > 0) return withList(w, active, () => []);
  return { ...w, main: { ...w.main, hidden: [...all] } };
}

/** Swap a symbol with its neighbour on screen (-1 up, +1 down). */
export function move(all: string[], w: Watchlists, active: number, symbol: string, by: -1 | 1): Watchlists {
  const shown = members(all, w, active);
  const i = shown.indexOf(symbol);
  const other = shown[i + by];
  if (i < 0 || other === undefined) return w;
  const swap = (list: string[]) => list.map((s) => (s === symbol ? other : s === other ? symbol : s));
  // symbols this account can't trade stay where they are
  if (active > 0) return withList(w, active, swap);
  const full = [...w.main.order, ...shown.filter((s) => !w.main.order.includes(s))];
  return { ...w, main: { ...w.main, order: swap(full) } };
}

/** Drop a symbol where another one is: it takes that place and the others make room. */
export function relocate(all: string[], w: Watchlists, active: number, symbol: string, target: string): Watchlists {
  const shown = members(all, w, active);
  const from = shown.indexOf(symbol);
  const to = shown.indexOf(target);
  if (from < 0 || to < 0 || from === to) return w;
  const next = shown.filter((s) => s !== symbol);
  next.splice(to, 0, symbol);
  // symbols this account can't trade (or that are hidden) keep their place after the visible ones
  if (active > 0) return withList(w, active, (l) => [...next, ...l.filter((s) => !next.includes(s))]);
  return { ...w, main: { ...w.main, order: [...next, ...w.main.order.filter((s) => !next.includes(s))] } };
}

const strings = (v: unknown): string[] =>
  Array.isArray(v) ? [...new Set(v.filter((s): s is string => typeof s === "string"))] : [];

/** Whatever was stored, return exactly three clean lists. */
export function cleanLists(value: unknown): Lists {
  const v: unknown[] = Array.isArray(value) ? value : [];
  return [0, 1, 2].map((i) => strings(v[i]));
}

export function cleanSymbols(value: unknown): string[] {
  return strings(value);
}

export function cleanMain(value: unknown): Main {
  const v = (value ?? {}) as { hidden?: unknown; order?: unknown };
  return { hidden: strings(v.hidden), order: strings(v.order) };
}
