import { describe, expect, it } from "vitest";
import { journal, useJournal } from "./journal";
import { resetSession } from "./session";
import { useTrading } from "./trading";
import { useUi } from "./ui";

describe("sign-out", () => {
  it("clears account data, the journal and open windows", () => {
    useUi.getState().editPosition(80000001);
    journal("ok", "Trade", "order #1 filled");
    useTrading.setState({ login: 1000001 });
    resetSession();
    expect(useUi.getState()).toMatchObject({ editTicket: null, orderSymbol: null });
    expect(useJournal.getState().entries).toEqual([]);
    expect(useTrading.getState()).toMatchObject({ login: null, positions: [], accounts: [] });
  });
});
