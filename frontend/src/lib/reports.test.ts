import { describe, expect, it } from "vitest";
import type { Deal } from "../api/types";
import { collect, periodRange, pnlBy, toCsv, totals, within } from "./reports";

const deal = (entry: "IN" | "OUT", profit: string, commission = "0", swap = "0", symbol = "EURUSD") =>
  ({ entry, profit, commission, swap, volume: "0.10", symbol, executed_at: "2026-11-30T10:00:00Z" }) as Deal;

describe("reports", () => {
  const now = Date.parse("2026-11-30T15:00:00Z");

  it("counts whole UTC days up to today", () => {
    const today = periodRange("today", now)!;
    expect(within("2026-11-30T00:00:00Z", today)).toBe(true);
    expect(within("2026-11-29T23:59:59Z", today)).toBe(false);
    expect(within("2026-11-24T00:00:00Z", periodRange("week", now)!)).toBe(true);
    expect(within("2026-11-23T23:59:59Z", periodRange("week", now)!)).toBe(false);
  });

  it("includes both custom dates and refuses a backwards range", () => {
    const r = periodRange("custom", now, "2026-11-01", "2026-11-02")!;
    expect(within("2026-11-02T23:59:59Z", r)).toBe(true);
    expect(within("2026-11-03T00:00:00Z", r)).toBe(false);
    expect(periodRange("custom", now, "2026-11-02", "2026-11-01")).toBeNull();
    expect(periodRange("custom", now, "", "2026-11-01")).toBeNull();
  });

  it("sums money exactly: trades are closing deals, commission counts on both", () => {
    const t = totals([deal("IN", "0", "0.10"), deal("OUT", "0.30", "0.10", "-0.01"), deal("OUT", "-0.10")]);
    expect(t).toMatchObject({ trades: 2, lots: "0.20", profit: "0.20", commission: "0.20", swap: "-0.01", net: "-0.01",
      gain: "0.30", loss: "-0.10", winRate: "50.0%" });
    expect(totals([]).winRate).toBe("—");
    const rows = pnlBy([deal("OUT", "1"), deal("OUT", "2", "0", "0", "XAUUSD"), deal("OUT", "3")], (d) => d.symbol);
    expect(rows.map((r) => [r.key, r.trades, r.net])).toEqual([["EURUSD", 2, "4.00"], ["XAUUSD", 1, "2.00"]]);
  });

  it("pages until the history is older than the period, and says when it was cut short", async () => {
    const all = ["30", "29", "28", "27", "26"].map((d) => `2026-11-${d}T00:00:00Z`);
    const asked: number[] = [];
    const page = async (offset: number) => { asked.push(offset); return all.slice(offset, offset + 2); };
    const got = await collect(page, (x) => x, Date.parse("2026-11-29T00:00:00Z"), 2);
    expect(asked).toEqual([0, 2]);
    expect(got.complete).toBe(true);
    expect((await collect(page, (x) => x, 0, 2, 1)).complete).toBe(false);
    expect((await collect(page, (x) => x, 0, 2)).rows).toHaveLength(5);
  });

  it("writes CSV that cannot smuggle a formula, and keeps negative numbers as numbers", () => {
    expect(toCsv(["a", "b"], [["-1.50", '=HYPERLINK("x")'], [null, "x,y"], ["@cmd", "- note"]])).toBe(
      'a,b\r\n-1.50,"\'=HYPERLINK(""x"")"\r\n,"x,y"\r\n\'@cmd,\'- note\r\n');
  });
});
