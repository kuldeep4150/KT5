import { describe, expect, it } from "vitest";
import { clampSize, SIZES, useLayout } from "./layout";

describe("panel sizes", () => {
  it("stay within limits and repair what was stored", () => {
    expect(clampSize("watch", 10)).toBe(SIZES.watch.min);
    expect(clampSize("watch", 9999)).toBe(SIZES.watch.max);
    expect(clampSize("tools", 300.6)).toBe(301);
    expect(clampSize("tools", "300")).toBe(SIZES.tools.initial);
    expect(clampSize("tools", NaN)).toBe(SIZES.tools.initial);
  });

  it("change one panel at a time", () => {
    useLayout.getState().resize("watch", 400);
    expect(useLayout.getState()).toMatchObject({ watch: 400, tools: SIZES.tools.initial });
  });
});
