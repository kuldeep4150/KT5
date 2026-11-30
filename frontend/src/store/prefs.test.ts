import { describe, expect, it } from "vitest";
import { cleanPrefs, DEFAULTS, usePrefs } from "./prefs";
import { useUi } from "./ui";

describe("preferences", () => {
  it("repairs whatever was stored", () => {
    expect(cleanPrefs(null)).toEqual(DEFAULTS);
    expect(cleanPrefs({ kind: "X", lots: "-1", start: "admin" })).toEqual(DEFAULTS);
    expect(cleanPrefs({ kind: "STOP", lots: "0.50", start: "trade" })).toEqual({ kind: "STOP", lots: "0.50", start: "trade" });
  });

  it("are what the terminal starts from after a reset", () => {
    usePrefs.getState().save({ lots: "0.25", start: "trade" });
    useUi.getState().reset();
    expect(useUi.getState()).toMatchObject({ lots: "0.25", page: "trade", oneClick: false });
  });
});
