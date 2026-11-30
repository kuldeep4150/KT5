/* The chart's switches, remembered in this browser. */
import { create } from "zustand";

export interface ChartView {
  autoScroll: boolean; // keep the newest candle in view
  shift: boolean; // leave empty room to the right of the newest candle
  panel: boolean; // show the SELL / BUY buttons on the chart
}

const KEY = "kt5.chartview";
const DEFAULTS: ChartView = { autoScroll: true, shift: false, panel: true };

/** Empty bars to the right of the newest candle: with the shift on, about a fifth of the chart. */
export const rightRoom = (shift: boolean, width: number, barSpacing: number) =>
  shift ? Math.max(3, Math.round((width * 0.2) / Math.max(barSpacing, 0.5))) : 0;

function stored(): ChartView {
  try {
    const v = JSON.parse(localStorage.getItem(KEY) ?? "null");
    return {
      autoScroll: typeof v?.autoScroll === "boolean" ? v.autoScroll : DEFAULTS.autoScroll,
      shift: typeof v?.shift === "boolean" ? v.shift : DEFAULTS.shift,
      panel: typeof v?.panel === "boolean" ? v.panel : DEFAULTS.panel,
    };
  } catch {
    return DEFAULTS;
  }
}

export const useChartView = create<ChartView & { toggle(key: keyof ChartView): void }>((set, get) => ({
  ...stored(),
  toggle(key) {
    const { autoScroll, shift, panel } = get();
    const next = { autoScroll, shift, panel, [key]: !get()[key] };
    try {
      localStorage.setItem(KEY, JSON.stringify(next));
    } catch {
      /* not remembered */
    }
    set(next);
  },
}));
