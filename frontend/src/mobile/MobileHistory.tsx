/* History screen: deposit, withdrawal, profit, swap, commission and balance, then the deals and money movements. */
import { useEffect, useState } from "react";
import { api } from "../api/client";
import type { Deal, LedgerLine } from "../api/types";
import { HISTORY_PERIODS, historySummary, periodStart, type HistoryPeriod } from "../lib/mobile";
import { D, signClass } from "../lib/num";
import { useCash } from "../store/currency";
import { useTrading } from "../store/trading";
import { Rows, utc } from "./parts";

const LIMIT = 500;

export default function MobileHistory() {
  const login = useTrading((s) => s.login);
  const lastDeal = useTrading((s) => s.deals[0]?.ticket);
  const balance = useTrading((s) => s.state?.balance);
  const cash = useCash();
  const [period, setPeriod] = useState<HistoryPeriod>("week");
  const [view, setView] = useState<"deals" | "money">("deals");
  const [deals, setDeals] = useState<Deal[]>([]);
  const [ledger, setLedger] = useState<LedgerLine[]>([]);
  const [error, setError] = useState("");

  useEffect(() => {
    if (login === null) return;
    let alive = true;
    const base = `/api/v1/accounts/${login}`;
    Promise.all([api.get<Deal[]>(`${base}/deals?limit=${LIMIT}`), api.get<LedgerLine[]>(`${base}/ledger?limit=${LIMIT}`)])
      .then(([d, l]) => { if (alive) { setDeals(d); setLedger(l); setError(""); } })
      .catch((e) => { if (alive) setError(String(e.message ?? e)); });
    return () => { alive = false; };
  }, [login, lastDeal]);

  const from = periodStart(period, Date.now());
  const shownDeals = deals.filter((d) => Date.parse(d.executed_at) >= from);
  const shownLedger = ledger.filter((l) => Date.parse(l.posted_at) >= from);
  const sum = historySummary(shownLedger);
  const truncated = deals.length >= LIMIT || ledger.length >= LIMIT;

  return (
    <div className="h-full space-y-3 overflow-auto bg-bg p-3">
      <select className="field py-2.5" aria-label="Period" value={period} onChange={(e) => setPeriod(e.target.value as HistoryPeriod)}>
        {HISTORY_PERIODS.map(([k, v]) => <option key={k} value={k}>{v}</option>)}
      </select>
      <Rows label="History summary" items={[
        ["Deposit", cash.text(sum.deposit)],
        ["Withdrawal", cash.text(sum.withdrawal), signClass(sum.withdrawal)],
        ["Profit", cash.text(sum.profit), signClass(sum.profit)],
        ["Swap", cash.text(sum.swap), signClass(sum.swap)],
        ["Commission", cash.text(sum.commission), signClass(sum.commission)],
        ["Balance", cash.text(balance)],
      ]} />
      {truncated && <p className="text-warn">Only the latest {LIMIT} entries are loaded, so older totals may be incomplete.</p>}
      {error && <p className="text-down">{error}</p>}

      <div role="tablist" aria-label="History list" className="flex rounded-lg bg-raised p-0.5">
        {([["deals", "Deals"], ["money", "Money"]] as const).map(([id, label]) => (
          <button key={id} role="tab" aria-selected={view === id} onClick={() => setView(id)}
            className={`flex-1 rounded-md py-2 text-[13px] font-semibold ${view === id ? "bg-panel text-ink shadow" : "text-muted"}`}>{label}</button>
        ))}
      </div>

      {view === "deals" && (
        <ul className="space-y-2" aria-label="Deals">
          {shownDeals.map((d) => {
            const net = D(d.profit).plus(d.swap).minus(d.commission).toFixed(2);
            return (
              <li key={d.ticket} className="rounded-xl border border-line bg-panel p-3">
                <div className="flex items-start justify-between gap-2">
                  <div>
                    <b className="text-[15px]">{d.symbol}</b>{" "}
                    <span className={`font-semibold ${d.side === "BUY" ? "text-buy" : "text-down"}`}>{d.side.toLowerCase()} {d.volume}</span>
                    <span className="text-muted"> · {d.entry === "IN" ? "open" : "close"}</span>
                  </div>
                  <b className={`text-[15px] ${signClass(net)}`}>{cash.text(net)}</b>
                </div>
                <div className="text-[13px]">@ {d.price}</div>
                <div className="text-[11px] text-muted">{utc(d.executed_at)} UTC · #{d.ticket}</div>
              </li>
            );
          })}
          {shownDeals.length === 0 && <li className="rounded-xl border border-dashed border-line p-4 text-center text-muted">No deals in this period</li>}
        </ul>
      )}

      {view === "money" && (
        <ul className="space-y-2" aria-label="Money movements">
          {shownLedger.map((l, i) => (
            <li key={`${l.entry_id}-${i}`} className="rounded-xl border border-line bg-panel p-3">
              <div className="flex items-start justify-between gap-2">
                <b className="text-[14px]">{l.entry_type.replace(/_/g, " ").toLowerCase()}{l.ledger === "CREDIT" ? " (credit)" : ""}</b>
                <b className={`text-[15px] ${signClass(l.amount)}`}>{cash.text(l.amount)}</b>
              </div>
              {l.description && <div className="text-[12px] text-muted">{l.description}</div>}
              <div className="text-[11px] text-muted">{utc(l.posted_at)} UTC · balance {cash.text(l.balance_after)}</div>
            </li>
          ))}
          {shownLedger.length === 0 && <li className="rounded-xl border border-dashed border-line p-4 text-center text-muted">No money movements in this period</li>}
        </ul>
      )}
    </div>
  );
}
