/* Where to draw candles in a picture of a given size (display only, so plain numbers). */
import type { Bar } from "../api/types";

export interface Candle { x: number; wickTop: number; wickBottom: number; bodyTop: number; bodyHeight: number; up: boolean }
export interface Plot { candles: Candle[]; step: number; y(price: number): number; line: string }

/** `live` (the current price) is kept inside the picture too. */
export function candlePlot(bars: Bar[], width: number, height: number, live?: number): Plot | null {
  if (!bars.length) return null;
  const prices = bars.flatMap((b) => [Number(b.h), Number(b.l)]);
  if (live !== undefined && Number.isFinite(live)) prices.push(live);
  const top = Math.max(...prices);
  const span = top - Math.min(...prices) || 1; // a flat market still draws
  const pad = height * 0.08;
  const y = (price: number) => pad + ((top - price) / span) * (height - pad * 2);
  const step = width / bars.length;
  const candles = bars.map((b, i) => {
    const o = Number(b.o), c = Number(b.c);
    return {
      x: step * (i + 0.5), wickTop: y(Number(b.h)), wickBottom: y(Number(b.l)),
      bodyTop: y(Math.max(o, c)), bodyHeight: Math.max(1, Math.abs(y(o) - y(c))), up: c >= o,
    };
  });
  // the closing prices joined, for the soft area under the candles
  const line = candles.map((k, i) => `${i ? "L" : "M"}${k.x.toFixed(1)} ${y(Number(bars[i].c)).toFixed(1)}`).join("");
  return { candles, step, y, line };
}
