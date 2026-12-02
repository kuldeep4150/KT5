import { describe, expect, it } from "vitest";
import type { LedgerLine } from "../api/types";
import { historySummary, periodStart } from "./mobile";

const line = (entry_type: string, amount: string, ledger: "BALANCE" | "CREDIT" = "BALANCE"): LedgerLine =>
  ({ entry_id: 1, posted_at: "2026-12-01T00:00:00Z", entry_type, description: "", ledger, amount, balance_after: "0" });

describe("historySummary", () => {
  it("splits money movements into the six figures", () => {
    const s = historySummary([
      line("TRANSFER", "300.00"), line("DEPOSIT", "10.45"), line("TRANSFER", "-320.40"), line("WITHDRAWAL", "-5.00"),
      line("TRADE_PNL", "12.50"), line("TRADE_PNL", "-2.49"), line("SWAP", "-0.10"), line("COMMISSION", "-0.30"),
    ]);
    expect(s).toEqual({ deposit: "310.45", withdrawal: "-325.40", profit: "10.01", swap: "-0.10", commission: "-0.30" });
  });
  it("leaves credit lines out", () => {
    expect(historySummary([line("CREDIT_IN", "50.00", "CREDIT")]).deposit).toBe("0.00");
  });
});

describe("periodStart", () => {
  const now = Date.UTC(2026, 11, 2, 10, 0, 0);
  it("counts whole UTC days", () => {
    expect(periodStart("today", now)).toBe(Date.UTC(2026, 11, 2));
    expect(periodStart("week", now)).toBe(Date.UTC(2026, 10, 26));
    expect(periodStart("month", now)).toBe(Date.UTC(2026, 10, 3));
    expect(periodStart("all", now)).toBe(0);
  });
});
