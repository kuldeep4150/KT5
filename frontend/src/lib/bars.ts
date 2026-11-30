import type { Bar, Timeframe } from "../api/types";
import { D } from "./num";

const MINUTES: Record<Exclude<Timeframe, "W1" | "MN">, number> =
  { M1: 1, M5: 5, M15: 15, M30: 30, H1: 60, H4: 240, D1: 1440 };

/** Bar open time (epoch s, UTC) containing `tMs`; matches the server's roll-up buckets. */
export function bucketStart(tMs: number, tf: Timeframe): number {
  const d = new Date(tMs);
  if (tf === "W1") {
    return Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate() - ((d.getUTCDay() + 6) % 7)) / 1000;
  }
  if (tf === "MN") return Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), 1) / 1000;
  const size = MINUTES[tf] * 60;
  return Math.floor(tMs / 1000 / size) * size;
}

/** Apply a live bid: update the last bar or open a new one. Older ticks return null. */
export function applyTick(last: Bar | undefined, bid: string, tMs: number, tf: Timeframe): Bar | null {
  const t = bucketStart(tMs, tf);
  if (!last || t > last.t) return { t, o: bid, h: bid, l: bid, c: bid, v: 1 };
  if (t < last.t) return null;
  return { t, o: last.o, c: bid, v: last.v + 1, h: D(bid).gt(last.h) ? bid : last.h, l: D(bid).lt(last.l) ? bid : last.l };
}

/** A candle's opening time as MT5 writes it, in UTC: "2026.11.30 16:15". */
export const barTime = (t: number) => new Date(t * 1000).toISOString().slice(0, 16).replace("T", " ").replace(/-/g, ".");
