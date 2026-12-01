import { describe, expect, it } from "vitest";
import { movableUsd } from "./wallet";

describe("main wallet", () => {
  it("moves back only the account's own, unused money", () => {
    expect(movableUsd("500.00", "620.00", false)).toBe("500.00"); // profit and credit stay
    expect(movableUsd("500.00", "120.50", false)).toBe("120.50"); // margin in use stays
    expect(movableUsd("500.00", "-3.00", false)).toBe("0.00");
    expect(movableUsd("-1.00", undefined, false)).toBe("0.00");
  });

  it("counts a Cent account in USD, rounding down", () => {
    expect(movableUsd("1234.00", undefined, true)).toBe("12.34");
    expect(movableUsd("999.99", undefined, true)).toBe("9.99");
  });
});
