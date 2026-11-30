import { create } from "zustand";
import { isNum } from "../lib/num";

export const KINDS = ["MARKET", "LIMIT", "STOP"] as const;
export type Kind = (typeof KINDS)[number];
export const START_PAGES = ["dashboard", "trade"] as const;
export type StartPage = (typeof START_PAGES)[number];
export interface Prefs { kind: Kind; lots: string; start: StartPage }

const KEY = "kt5.preferences"; // kept in this browser only
export const DEFAULTS: Prefs = { kind: "MARKET", lots: "0.10", start: "dashboard" };

export const validLots = (v: string) => isNum(v) && Number(v) > 0 && Number(v) <= 1000;

/** Whatever was stored, return usable preferences. */
export function cleanPrefs(v: unknown): Prefs {
  const p = (v ?? {}) as Partial<Prefs>;
  return {
    kind: KINDS.includes(p.kind as Kind) ? (p.kind as Kind) : DEFAULTS.kind,
    lots: typeof p.lots === "string" && validLots(p.lots) ? p.lots : DEFAULTS.lots,
    start: START_PAGES.includes(p.start as StartPage) ? (p.start as StartPage) : DEFAULTS.start,
  };
}

function stored(): Prefs {
  try {
    return cleanPrefs(JSON.parse(localStorage.getItem(KEY) ?? "null"));
  } catch {
    return DEFAULTS;
  }
}

export const usePrefs = create<Prefs & { save(change: Partial<Prefs>): void }>((set, get) => ({
  ...stored(),
  save(change) {
    const { kind, lots, start } = get();
    const next = cleanPrefs({ kind, lots, start, ...change });
    try {
      localStorage.setItem(KEY, JSON.stringify(next));
    } catch {
      /* not remembered */
    }
    set(next);
  },
}));
