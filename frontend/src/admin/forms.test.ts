import { describe, expect, it } from "vitest";
import { all, canWrite, diff, isStaff, outcomeUnknown, toValues, type Field } from "./forms";

const F: Field[] = [
  { key: "markup", label: "Markup", type: "int" },
  { key: "swap", label: "Swap", type: "dec", nullable: true },
  { key: "on", label: "On", type: "bool" },
  { key: "name", label: "Name", type: "text" },
];
const row = { markup: 10, swap: "-3.5", on: true, name: "x" };

describe("settings forms", () => {
  it("sends nothing when nothing really changed", () => {
    const v = toValues(F, row);
    expect(diff(F, row, { ...v, swap: "-3.50" })).toEqual({ changes: {}, errors: [] });
  });
  it("sends only changed fields, keeping decimals as strings", () => {
    const v = toValues(F, row);
    expect(diff(F, row, { ...v, markup: "12", swap: "-4.25", on: false }).changes).toEqual({ markup: 12, swap: "-4.25", on: false });
  });
  it("clearing a nullable field sends null; clearing a required one is an error", () => {
    const v = toValues(F, row);
    expect(diff(F, row, { ...v, swap: "" }).changes).toEqual({ swap: null });
    expect(diff(F, row, { ...v, markup: "" }).errors).toEqual(["Markup is required"]);
    expect(diff(F, row, { ...v, markup: "1.5" }).errors).toHaveLength(1);
    expect(diff(F, row, { ...v, swap: "1e5" }).errors).toHaveLength(1);
  });
  it("whole-row bodies include every field", () => {
    expect(all(F, toValues(F, { ...row, swap: null })).body).toEqual({ markup: 10, swap: null, on: true, name: "x" });
  });
  it("an \"All\" choice in a nullable select is sent as null, not rejected", () => {
    const f: Field[] = [{ key: "group", label: "Group", type: "select", options: ["", "A"], nullable: true }];
    expect(all(f, toValues(f, { group: null }))).toEqual({ body: { group: null }, errors: [] });
  });
  it("only a missing answer or server failure leaves a money operation's outcome unknown", () => {
    expect([0, 500, 502, 503, 504, 403, 409, 422].map(outcomeUnknown)).toEqual([true, true, true, true, true, false, false, false]);
  });
  it("roles", () => {
    expect([isStaff("CLIENT"), isStaff("DEALER"), canWrite("DEALER"), canWrite("ADMIN"), isStaff(undefined)])
      .toEqual([false, true, false, true, false]);
  });
});
