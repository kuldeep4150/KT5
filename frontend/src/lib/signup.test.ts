import { describe, expect, it } from "vitest";
import { mobileProblem } from "./signup";

describe("mobile number", () => {
  it("needs the country code, and forgives spacing", () => {
    expect(mobileProblem("+91 98765-43210")).toBe("");
    expect(mobileProblem("+44 (20) 7946 0958")).toBe("");
    expect(mobileProblem("")).toBe(""); // the form says a field is required itself
    for (const bad of ["9876543210", "+0123456789", "+91", "+91 abcde 12345", "+1234567890123456"]) {
      expect(mobileProblem(bad)).not.toBe("");
    }
  });
});
