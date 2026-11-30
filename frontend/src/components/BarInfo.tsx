/* Time, open, high, low, close and volume of one candle, as in MT5's status line. */
import { create } from "zustand";
import type { Bar } from "../api/types";
import { barTime } from "../lib/bars";

/** The candle under the mouse, otherwise the newest one. Kept apart from the chart so that
 *  every price only redraws this line. */
export const useBarInfo = create<{ bar: Bar | null; show(bar: Bar | null): void }>((set) => ({
  bar: null,
  show: (bar) => set({ bar }),
}));

export default function BarInfo() {
  const bar = useBarInfo((s) => s.bar);
  const cells: [string, string | number][] = bar
    ? [["O", bar.o], ["H", bar.h], ["L", bar.l], ["C", bar.c], ["V", bar.v]]
    : [["O", "—"], ["H", "—"], ["L", "—"], ["C", "—"], ["V", "—"]];
  return (
    <div className="flex shrink-0 flex-wrap justify-end divide-x divide-line border-t border-line bg-panel py-0.5 font-mono text-[11px]"
      aria-label="Candle values" title="Volume is the number of price changes in the candle">
      <span className="px-2">{bar ? barTime(bar.t) : "—"}</span>
      {cells.map(([k, v]) => <span key={k} className="px-2"><span className="text-muted">{k}: </span>{v}</span>)}
    </div>
  );
}
