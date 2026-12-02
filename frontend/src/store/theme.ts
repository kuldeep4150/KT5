import { create } from "zustand";

export type Mode = "light" | "dark";
export const ACCENTS = ["blue", "indigo", "teal", "purple"] as const;
export type Accent = (typeof ACCENTS)[number];

const KEY = "kt5.theme";

/** A per-browser preference: storage may be missing or refused, then the default is used. */
function stored(): { mode: Mode; accent: Accent } {
  try {
    const v = JSON.parse(localStorage.getItem(KEY) ?? "null");
    return {
      mode: v?.mode === "light" ? "light" : "dark", // dark unless the viewer chose light
      accent: ACCENTS.includes(v?.accent) ? v.accent : "blue",
    };
  } catch {
    return { mode: "dark", accent: "blue" };
  }
}

function apply(mode: Mode, accent: Accent) {
  if (typeof document === "undefined") return;
  document.documentElement.dataset.theme = mode;
  document.documentElement.dataset.accent = accent;
}

interface ThemeState {
  mode: Mode;
  accent: Accent;
  set(change: { mode?: Mode; accent?: Accent }): void;
}

export const useTheme = create<ThemeState>((set, get) => ({
  ...stored(),
  set(change) {
    const { mode, accent } = { ...get(), ...change };
    apply(mode, accent); // before the state change, so the chart reads the new colours
    try {
      localStorage.setItem(KEY, JSON.stringify({ mode, accent }));
    } catch {
      /* not remembered */
    }
    set({ mode, accent });
  },
}));

apply(useTheme.getState().mode, useTheme.getState().accent);

/** A theme colour as a plain CSS value, for the chart library (it can't read variables). */
export function cssColor(name: string): string {
  const v = getComputedStyle(document.documentElement).getPropertyValue(`--${name}`).trim();
  return `rgb(${v.split(/\s+/).join(", ")})`;
}
