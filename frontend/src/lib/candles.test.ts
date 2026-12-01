import { describe, expect, it } from "vitest";
import { candlePlot } from "./candles";

const bar = (o: string, h: string, l: string, c: string) => ({ t: 0, o, h, l, c, v: 1 });

describe("sign-in chart", () => {
  it("puts higher prices higher and colours by direction", () => {
    const p = candlePlot([bar("1", "3", "0.5", "2"), bar("2", "2.5", "1", "1.5")], 200, 100)!;
    expect(p.candles.map((c) => c.up)).toEqual([true, false]);
    expect(p.candles.map((c) => c.x)).toEqual([50, 150]);
    expect(p.y(3)).toBeLessThan(p.y(0.5));
    expect(p.candles[0].wickTop).toBeCloseTo(8);
    expect(p.candles[0].wickBottom).toBeCloseTo(92);
  });

  it("keeps the live price in view, and copes with nothing or a flat market", () => {
    expect(candlePlot([], 100, 100)).toBeNull();
    const p = candlePlot([bar("1", "1", "1", "1")], 100, 100, 2)!;
    expect(p.y(2)).toBeCloseTo(8);
    expect(candlePlot([bar("1", "1", "1", "1")], 100, 100)!.candles[0].bodyHeight).toBe(1);
  });
});
