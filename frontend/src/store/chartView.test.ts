import { describe, expect, it } from "vitest";
import { rightRoom, useChartView } from "./chartView";

describe("chart scrolling switches", () => {
  it("start with auto scroll only, and flip one at a time", () => {
    expect(useChartView.getState()).toMatchObject({ autoScroll: true, shift: false });
    useChartView.getState().toggle("shift");
    expect(useChartView.getState()).toMatchObject({ autoScroll: true, shift: true });
    useChartView.getState().toggle("autoScroll");
    expect(useChartView.getState()).toMatchObject({ autoScroll: false, shift: true });
  });

  it("leaves about a fifth of the chart empty when shifted, none otherwise", () => {
    expect(rightRoom(true, 900, 6)).toBe(30);
    expect(rightRoom(true, 0, 6)).toBe(3);
    expect(rightRoom(false, 900, 6)).toBe(0);
  });
});
