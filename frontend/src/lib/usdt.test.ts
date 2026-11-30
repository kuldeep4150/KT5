import { describe, expect, it } from "vitest";
import { explorerUrl, shortId, txProblem, validAmount } from "./usdt";

const h = "ab".repeat(32);

describe("USDT deposits", () => {
  it("checks the shape of a transaction ID per network", () => {
    expect(txProblem("TRC20", h)).toBe("");
    expect(txProblem("TRC20", `0x${h}`)).not.toBe("");
    expect(txProblem("BEP20", `0X${h.toUpperCase()}`)).toBe("");
    expect(txProblem("BEP20", h.slice(1))).not.toBe("");
    expect(txProblem("BEP20", "  ")).toBe("");
  });

  it("accepts amounts with at most two decimals", () => {
    expect(["10", "0.50", "999999999"].every(validAmount)).toBe(true);
    expect(["", "0", "-1", "1.001", "1e3", "1,5"].some(validAmount)).toBe(false);
  });

  it("links to the right explorer and cannot be steered elsewhere", () => {
    expect(explorerUrl("BEP20", `0x${h}`)).toBe(`https://bscscan.com/tx/0x${h}`);
    expect(explorerUrl("TRC20", "a/../b?x")).toBe("https://tronscan.org/#/transaction/a%2F..%2Fb%3Fx");
    expect(shortId(h)).toBe("ababababab…ababab");
  });
});
