import { describe, expect, it } from "vitest";
import { cashText, inRupees, shown, unit } from "./currency";

describe("rupee view", () => {
  it("shows one dollar as 100 rupees, without float error", () => {
    expect(shown("8", "USD", true)).toBe("800.00");
    expect(shown("-0.07", "USD", true)).toBe("-7.00");
    expect(cashText("9734.56", "USD", true)).toBe("973 456.00");
  });

  it("counts a Cent account's 100 USC as 100 rupees", () => {
    expect(shown("800.00", "USC", true)).toBe("800.00"); // 800 USC = 8 USD = 800 INR
    expect(unit("USC", true)).toBe("INR");
  });

  it("changes nothing in dollar mode or when there is no value", () => {
    expect(shown("8", "USD", false)).toBe("8");
    expect(unit("USC", false)).toBe("USC");
    expect(shown(undefined, "USD", true)).toBeUndefined();
    expect(cashText(null, "USD", true)).toBe("—");
  });

  it("rewrites profit in a message, and nothing else", () => {
    const text = "BUY 0.10 XAUUSD at 3600.00, profit -8.50 USD.";
    expect(inRupees(text, true)).toBe("BUY 0.10 XAUUSD at 3600.00, profit -850.00 INR.");
    expect(inRupees(text, false)).toBe(text);
    expect(inRupees("Deposit of 10 USDT added", true)).toBe("Deposit of 10 USDT added");
  });
});
