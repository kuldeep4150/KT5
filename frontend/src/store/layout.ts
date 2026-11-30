/* Panel sizes chosen by dragging, remembered in this browser. */
import { create } from "zustand";

export const SIZES = {
  watch: { initial: 320, min: 220, max: 560 }, // width of the symbol list
  tools: { initial: 256, min: 110, max: 640 }, // height of the trade panel under the chart
} as const;
export type Panel = keyof typeof SIZES;

const KEY = "kt5.layout";

export function clampSize(panel: Panel, v: unknown): number {
  const { initial, min, max } = SIZES[panel];
  return typeof v === "number" && Number.isFinite(v) ? Math.min(max, Math.max(min, Math.round(v))) : initial;
}

function stored(): Record<Panel, number> {
  let v: Partial<Record<Panel, unknown>> = {};
  try {
    v = JSON.parse(localStorage.getItem(KEY) ?? "null") ?? {};
  } catch {
    /* the standard sizes */
  }
  return { watch: clampSize("watch", v.watch), tools: clampSize("tools", v.tools) };
}

interface LayoutState extends Record<Panel, number> {
  resize(panel: Panel, size: number): void;
}

export const useLayout = create<LayoutState>((set, get) => ({
  ...stored(),
  resize(panel, size) {
    const next = { watch: get().watch, tools: get().tools, [panel]: clampSize(panel, size) };
    try {
      localStorage.setItem(KEY, JSON.stringify(next));
    } catch {
      /* not remembered */
    }
    set(next);
  },
}));
