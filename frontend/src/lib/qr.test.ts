import { describe, expect, it } from "vitest";
import { addressInQr, posterize, readQr, sameAddress } from "./qr";

describe("wallet QR codes", () => {
  it("finds the address inside the ways wallets write it", () => {
    expect(addressInQr(" TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t ")).toBe("TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t");
    expect(addressInQr("tron:TAbc?amount=1")).toBe("TAbc");
    expect(addressInQr("ethereum:0xAbC@56?value=0")).toBe("0xAbC");
  });

  it("ignores letter case only on BNB Smart Chain", () => {
    expect(sameAddress("BEP20", "0xAbC", "0xabc")).toBe(true);
    expect(sameAddress("TRC20", "TAbc", "Tabc")).toBe(false);
  });

  it("simplifies colours without mixing up dark and light", () => {
    const pixels = new Uint8ClampedArray([11, 14, 17, 255, 250, 252, 255, 200]);
    posterize(pixels);
    expect([...pixels]).toEqual([0, 0, 0, 255, 255, 255, 255, 200]);
  });

  it("says nothing when the browser cannot read QR codes", async () => {
    expect(await readQr({} as File)).toBeNull();
  });
});
