import { describe, expect, it } from "vitest";
import { featuredSymbols, initials } from "./name";

describe("top bar", () => {
  it("shows initials of the first and last name", () => {
    expect(initials("abhi jaipur")).toBe("AJ");
    expect(initials("  Demo   Trade  User ")).toBe("DU");
    expect(initials("Asha")).toBe("A");
    expect(initials("")).toBe("?");
    expect(initials(undefined)).toBe("?");
  });

  it("features two tradable symbols, keeping the chosen ones", () => {
    const all = ["EURUSD", "XAUUSD", "BTCUST", "GBPUSD"];
    expect(featuredSymbols([], all)).toEqual(["XAUUSD", "BTCUST"]);
    expect(featuredSymbols(["GBPUSD", "GONE"], all)).toEqual(["GBPUSD", "XAUUSD"]);
    expect(featuredSymbols(["GBPUSD", "GBPUSD"], all)).toEqual(["GBPUSD", "XAUUSD"]);
    expect(featuredSymbols([], ["EURUSD"])).toEqual(["EURUSD"]);
  });
});
