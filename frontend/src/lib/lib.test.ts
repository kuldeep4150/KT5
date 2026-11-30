import { describe, expect, it } from "vitest";
import type { Order, Position } from "../api/types";
import { applyTick, barTime, bucketStart } from "./bars";
import { ema, macd, rsi, sma } from "./indicators";
import { buildLines, dragResult } from "./lines";
import { money, pips, signClass, splitPrice, stepVolume } from "./num";

describe("candle time", () => {
  it("is written in UTC as in MT5", () => {
    expect(barTime(Date.UTC(2026, 10, 30, 16, 15) / 1000)).toBe("2026.11.30 16:15");
  });
});

describe("numbers", () => {
  it("formats money without float rounding", () => {
    expect(money("1234567.5")).toBe("1 234 567.50");
    expect(money("-0.1")).toBe("-0.10");
    expect(money("99999999999999.99")).toBe("99 999 999 999 999.99"); // beyond float precision
    expect(money(null)).toBe("—");
    expect(signClass("-0.00")).toBe("text-ink");
  });

  it("counts pips by instrument digits", () => {
    expect(pips("1.08000", "1.08200", 5)).toBe("20");
    expect(pips("150.500", "150.000", 3)).toBe("-50");
    expect(pips("2650.00", "2650.50", 2)).toBe("50"); // gold: 1 pip = 1 point
  });

  it("steps volume on the grid and clamps", () => {
    const spec = { volume_min: "0.01", volume_max: "50", volume_step: "0.01" };
    expect(stepVolume("0.10", 1, spec)).toBe("0.11");
    expect(stepVolume("0.01", -1, spec)).toBe("0.01");
    expect(stepVolume("50", 1, spec)).toBe("50.00");
    expect(stepVolume("0.015", 0, spec)).toBe("0.02");
    expect(stepVolume("abc", 0, spec)).toBe("0.01");
  });

  it("splits prices around the pip digits", () => {
    expect(splitPrice("1.08512", 5)).toEqual(["1.08", "51", "2"]);
    expect(splitPrice("2650.45", 2)).toEqual(["2650.", "45", ""]);
  });
});

describe("indicators", () => {
  it("SMA and EMA", () => {
    expect(sma([1, 2, 3, 4, 5], 3)).toEqual([null, null, 2, 3, 4]);
    expect(ema([1, 2, 3, 4, 5], 3)).toEqual([null, null, 2, 3, 4]); // linear series: EMA tracks exactly
    expect(ema([1], 3)).toEqual([null]);
  });

  it("RSI extremes and flat market", () => {
    const up = Array.from({ length: 20 }, (_, i) => i);
    expect(rsi(up, 14)[19]).toBe(100);
    expect(rsi(up.slice().reverse(), 14)[19]).toBe(0);
    expect(rsi(new Array(20).fill(5), 14)[19]).toBe(50);
    expect(rsi([1, 2], 14)).toEqual([null, null]);
  });

  it("MACD aligns signal and histogram to the input", () => {
    const v = Array.from({ length: 60 }, (_, i) => 100 + Math.sin(i / 5));
    const m = macd(v);
    expect(m.macd.findIndex((x) => x !== null)).toBe(25);
    expect(m.signal.findIndex((x) => x !== null)).toBe(33);
    expect(m.hist[59]).toBeCloseTo(m.macd[59]! - m.signal[59]!, 12);
  });
});

describe("live bars", () => {
  const t0 = Date.UTC(2026, 10, 25, 10, 7, 30); // a Wednesday

  it("buckets like the server", () => {
    expect(bucketStart(t0, "M5")).toBe(Date.UTC(2026, 10, 25, 10, 5) / 1000);
    expect(bucketStart(t0, "H4")).toBe(Date.UTC(2026, 10, 25, 8) / 1000);
    expect(bucketStart(t0, "W1")).toBe(Date.UTC(2026, 10, 23) / 1000); // Monday
    expect(bucketStart(t0, "MN")).toBe(Date.UTC(2026, 10, 1) / 1000);
  });

  it("updates, rolls over and ignores old ticks", () => {
    const a = applyTick(undefined, "1.10000", t0, "M1")!;
    const b = applyTick(a, "1.10050", t0 + 5000, "M1")!;
    const c = applyTick(b, "1.09950", t0 + 6000, "M1")!;
    expect([c.o, c.h, c.l, c.c, c.v]).toEqual(["1.10000", "1.10050", "1.09950", "1.09950", 3]);
    expect(applyTick(c, "1.2", t0 + 60_000, "M1")!.t).toBe(c.t + 60);
    expect(applyTick(c, "1.2", t0 - 120_000, "M1")).toBeNull();
  });
});

describe("chart lines", () => {
  const pos = (side: "BUY" | "SELL"): Position => ({
    ticket: 1, symbol: "EURUSD", side, volume: "0.10", price_open: "1.08000", sl: null, tp: null, margin: "0",
    commission: "0", swap: "0", opened_at: "", price_current: null, profit: null,
  });
  const order = { ticket: 9, symbol: "EURUSD", type: "BUY_LIMIT", volume_initial: "1", price_trigger: "1.07000", sl: "1.06000", tp: null } as Order;

  it("draws only this symbol and only levels that exist", () => {
    expect(buildLines("EURUSD", [pos("BUY")], [order]).map((l) => l.id)).toEqual(["entry:1", "pending:9", "psl:9"]);
    expect(buildLines("GBPUSD", [pos("BUY")], [order])).toEqual([]);
  });

  it.each([
    ["BUY", "1.09000", "TP"], ["BUY", "1.07000", "SL"], ["SELL", "1.07000", "TP"], ["SELL", "1.09000", "SL"],
  ] as const)("dragging a %s entry line to %s creates a %s", (side, price, label) => {
    const p = pos(side);
    const [entry] = buildLines("EURUSD", [p], []);
    expect(dragResult(entry, price, [p], [])).toMatchObject({ type: "position", label, [label.toLowerCase()]: price });
  });

  it("moving an SL keeps the TP, and moving a pending line moves only its price", () => {
    const p = { ...pos("BUY"), sl: "1.07000", tp: "1.09000" };
    const sl = buildLines("EURUSD", [p], []).find((l) => l.kind === "sl")!;
    expect(dragResult(sl, "1.07500", [p], [])).toMatchObject({ sl: "1.07500", tp: "1.09000" });
    const pending = buildLines("EURUSD", [], [order])[0];
    expect(dragResult(pending, "1.07100", [], [order])).toEqual({ type: "order", ticket: 9, price: "1.07100", sl: "1.06000", tp: null });
    expect(dragResult(pending, "1.07100", [], [])).toBeNull(); // filled or cancelled while dragging
  });
});
