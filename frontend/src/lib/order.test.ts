import { describe, expect, it } from "vitest";
import { lotUnits } from "./order";

describe("order window", () => {
  it("shows the units behind a volume, a hundredth on a cent account", () => {
    expect(lotUnits("0.10", "100000", false)).toBe("10000");
    expect(lotUnits("0.10", "100000", true)).toBe("100");
    expect(lotUnits("0.01", "100", true)).toBe("0.01");
    expect(lotUnits("", "100", false)).toBeNull();
  });
});
