import { describe, expect, it } from "vitest";
import { add, cleanLists, cleanMain, cleanSymbols, dayChange, members, move, previousClose, remove, visibleSymbols, type Watchlists } from "./watch";

const day = 86_400;
const bar = (t: number, c: string) => ({ t, o: c, h: c, l: c, c, v: 1 });
const all = ["EURUSD", "XAUUSD", "BTCUST"];
const empty: Watchlists = { main: cleanMain(null), lists: cleanLists(null) };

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
    const w = { ...empty, lists: [["XAUUSD", "GONE"], [], []] };
    const about = (s: string) => (s === "XAUUSD" ? "Gold" : s);
    expect(visibleSymbols(all, w, 0, "", about)).toEqual(all);
    expect(visibleSymbols(all, w, 1, "", about)).toEqual(["XAUUSD"]);
    expect(visibleSymbols(all, w, 2, "gold", about)).toEqual(["XAUUSD"]);
    expect(visibleSymbols(all, w, 1, "usd", about)).toEqual(["EURUSD", "XAUUSD"]);
  });

  it("deletes from the first list and adds back; a new symbol appears by itself", () => {
    const hidden = remove(empty, 0, "XAUUSD");
    expect(members(all, hidden, 0)).toEqual(["EURUSD", "BTCUST"]);
    expect(members([...all, "NEW"], hidden, 0)).toEqual(["EURUSD", "BTCUST", "NEW"]);
    expect(members(all, add(hidden, 0, "XAUUSD"), 0)).toEqual(all);
  });

  it("puts an added symbol at the end of an arranged list", () => {
    const arranged = move(all, empty, 0, "BTCUST", -1); // EUR, BTC, XAU
    const back = add(remove(arranged, 0, "EURUSD"), 0, "EURUSD");
    expect(members(all, back, 0)).toEqual(["BTCUST", "XAUUSD", "EURUSD"]);
  });

  it("adds, removes and moves in a personal list without duplicates", () => {
    let w = add(add(add(empty, 1, "EURUSD"), 1, "XAUUSD"), 1, "EURUSD");
    expect(members(all, w, 1)).toEqual(["EURUSD", "XAUUSD"]);
    w = move(all, w, 1, "XAUUSD", -1);
    expect(members(all, w, 1)).toEqual(["XAUUSD", "EURUSD"]);
    expect(move(all, w, 1, "XAUUSD", -1)).toBe(w); // already at the top
    expect(members(all, remove(w, 1, "XAUUSD"), 1)).toEqual(["EURUSD"]);
    expect(members(all, w, 0)).toEqual(all); // the other lists are untouched
  });

  it("moves past a symbol this account cannot trade", () => {
    const w = { ...empty, lists: [["EURUSD", "GONE", "XAUUSD"], [], []] };
    expect(move(all, w, 1, "XAUUSD", -1).lists[0]).toEqual(["XAUUSD", "GONE", "EURUSD"]);
  });

  it("keeps only symbol names for the dashboard's removed list", () => {
    expect(cleanSymbols(["A", 2, "A", null])).toEqual(["A"]);
    expect(cleanSymbols("A")).toEqual([]);
  });

  it("repairs whatever was stored", () => {
    expect(cleanLists([["A", 5, "A"], "x"])).toEqual([["A"], [], []]);
    expect(cleanMain({ hidden: "x", order: ["B", 1] })).toEqual({ hidden: [], order: ["B"] });
  });
});
