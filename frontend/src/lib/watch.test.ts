import { describe, expect, it } from "vitest";
import { cleanLists, dayChange, previousClose, toggle, visibleSymbols } from "./watch";

const day = 86_400;
const bar = (t: number, c: string) => ({ t, o: c, h: c, l: c, c, v: 1 });

describe("watchlist", () => {
  it("measures the change from the last close before today (UTC)", () => {
    const now = (10 * day + 3600) * 1000;
    expect(previousClose([bar(8 * day, "1.0"), bar(9 * day, "1.1"), bar(10 * day, "1.2")], now)).toBe("1.1");
    expect(previousClose([bar(7 * day, "1.0")], now)).toBe("1.0"); // after a weekend
    expect(previousClose([bar(10 * day, "1.2")], now)).toBeNull();
  });

  it("formats the change without float error", () => {
    expect(dayChange("1.08000", "1.07000", 5)).toEqual({ diff: "+0.01000", percent: "+0.93%", dir: 1 });
    expect(dayChange("99.50", "100.00", 2)).toEqual({ diff: "-0.50", percent: "-0.50%", dir: -1 });
    expect(dayChange("100.00", "100.00", 2)?.dir).toBe(0);
    expect(dayChange(undefined, "1", 2)).toBeNull();
    expect(dayChange("1", null, 2)).toBeNull();
  });

  it("shows a personal list, and searches every tradable symbol", () => {
    const all = ["EURUSD", "XAUUSD", "BTCUST"];
    const lists = [["XAUUSD", "GONE"], [], []];
    const about = (s: string) => (s === "XAUUSD" ? "Gold" : s);
    expect(visibleSymbols(all, lists, 0, "", about)).toEqual(all);
    expect(visibleSymbols(all, lists, 1, "", about)).toEqual(["XAUUSD"]);
    expect(visibleSymbols(all, lists, 2, "gold", about)).toEqual(["XAUUSD"]);
    expect(visibleSymbols(all, lists, 1, "usd", about)).toEqual(["EURUSD", "XAUUSD"]);
  });

  it("adds, removes and repairs stored lists", () => {
    const one = toggle(cleanLists(null), 0, "EURUSD");
    expect(one).toEqual([["EURUSD"], [], []]);
    expect(toggle(one, 0, "EURUSD")).toEqual([[], [], []]);
    expect(cleanLists([["A", 5], "x"])).toEqual([["A"], [], []]);
  });
});
