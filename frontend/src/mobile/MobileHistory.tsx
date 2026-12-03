/* History screen, laid out like the MetaTrader phone app: Positions, Orders and Deals, then the totals. */
import { useEffect, useMemo, useState } from "react";
import { api } from "../api/client";
import type { Deal, LedgerLine, Order } from "../api/types";
import { HISTORY_PERIODS, historySummary, periodStart, type HistoryPeriod } from "../lib/mobile";
import { D, signClass } from "../lib/num";
import { useCash } from "../store/currency";
import { useTrading } from "../store/trading";
import { Rows, stamp } from "./parts";

const LIMIT = 500;
type View = "positions" | "orders" | "deals";
const VIEWS: [View, string][] = [["positions", "Positions"], ["orders", "Orders"], ["deals", "Deals"]];
const side = (s: string) => (s.startsWith("BUY") || s === "BUY" ? "text-buy" : "text-down");
const net = (d: Deal) => D(d.profit).plus(d.swap).minus(d.commission);

/** One closed position: its opening deal(s) and closing deal(s) put together. */
interface Closed { id: number; symbol: string; side: "BUY" | "SELL"; volume: string; open: string | null; close: string; at: string; net: string }

function closedPositions(deals: Deal[]): Closed[] {
  const byPosition = new Map<number, Deal[]>();
  for (const d of deals) byPosition.set(d.position_ticket, [...(byPosition.get(d.position_ticket) ?? []), d]);
  const out: Closed[] = [];
  for (const [id, list] of byPosition) {
    const outs = list.filter((d) => d.entry === "OUT");
    if (!outs.length) continue;
    const ins = list.filter((d) => d.entry === "IN");
    const last = outs.reduce((a, b) => (Date.parse(b.executed_at) > Date.parse(a.executed_at) ? b : a));
    out.push({
      id, symbol: last.symbol, side: ins[0]?.side ?? (last.side === "BUY" ? "SELL" : "BUY"),
      volume: outs.reduce((s, d) => s.plus(d.volume), D(0)).toString(), open: ins[0]?.price ?? null, close: last.price,
      at: last.executed_at, net: list.reduce((s, d) => s.plus(net(d)), D(0)).toFixed(2),
    });
  }
  return out.sort((a, b) => Date.parse(b.at) - Date.parse(a.at));
}

export default function MobileHistory() {
  const login = useTrading((s) => s.login);
  const lastDeal = useTrading((s) => s.deals[0]?.ticket);
  const balance = useTrading((s) => s.state?.balance);
  const credit = useTrading((s) => s.state?.credit);
  const cash = useCash();
  const [period, setPeriod] = useState<HistoryPeriod>("week");
  const [view, setView] = useState<View>("positions");
  const [deals, setDeals] = useState<Deal[]>([]);
  const [ledger, setLedger] = useState<LedgerLine[]>([]);
  const [orders, setOrders] = useState<Order[]>([]);
  const [error, setError] = useState("");

  useEffect(() => {
    if (login === null) return;
    let alive = true;
    const base = `/api/v1/accounts/${login}`;
    Promise.all([api.get<Deal[]>(`${base}/deals?limit=${LIMIT}`), api.get<LedgerLine[]>(`${base}/ledger?limit=${LIMIT}`),
                 api.get<Order[]>(`${base}/orders?active=false&limit=${LIMIT}`)])
      .then(([d, l, o]) => { if (alive) { setDeals(d); setLedger(l); setOrders(o); setError(""); } })
      .catch((e) => { if (alive) setError(String(e.message ?? e)); });
    return () => { alive = false; };
  }, [login, lastDeal]);

  const from = periodStart(period, Date.now());
  const shownDeals = deals.filter((d) => Date.parse(d.executed_at) >= from);
  const shownLedger = ledger.filter((l) => Date.parse(l.posted_at) >= from);
  const shownOrders = orders.filter((o) => Date.parse(o.done_at ?? o.created_at) >= from);
  const positions = useMemo(() => closedPositions(shownDeals), [shownDeals]);
  const sum = historySummary(shownLedger);
  // deposits, withdrawals and corrections: the "Balance" lines of the Deals list
  const moneyLines = shownLedger.filter((l) => !["TRADE_PNL", "SWAP", "COMMISSION"].includes(l.entry_type));
  const dealRows = useMemo(() => [
    ...shownDeals.map((d) => ({ at: d.executed_at, deal: d, line: null as LedgerLine | null })),
    ...moneyLines.map((l) => ({ at: l.posted_at, deal: null as Deal | null, line: l })),
  ].sort((a, b) => Date.parse(b.at) - Date.parse(a.at)), [shownDeals, moneyLines]);
  const truncated = deals.length >= LIMIT || ledger.length >= LIMIT || orders.length >= LIMIT;
  const row = "flex items-start justify-between gap-2 border-b border-line/40 px-3 py-1.5";
  const empty = (text: string) => <li className="p-4 text-center text-muted">{text}</li>;

  return (
    <div className="flex h-full flex-col bg-bg">
      <div className="flex shrink-0 items-center gap-1.5 border-b border-line px-2 py-1.5">
        <div role="tablist" aria-label="History list" className="flex flex-1 rounded-full bg-raised p-0.5">
          {VIEWS.map(([id, label]) => (
            <button key={id} role="tab" aria-selected={view === id} onClick={() => setView(id)}
              className={`flex-1 rounded-full py-1 text-[13px] font-semibold ${view === id ? "bg-bg text-ink shadow" : "text-muted"}`}>{label}</button>
          ))}
        </div>
        <select className="field w-auto rounded-full py-1 pl-2.5 pr-1 text-[13px]" aria-label="Period" value={period}
          onChange={(e) => setPeriod(e.target.value as HistoryPeriod)}>
          {HISTORY_PERIODS.map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
      </div>

      <div className="min-h-0 flex-1 overflow-auto">
        {error && <p className="px-3 py-1 text-down">{error}</p>}
        {view === "positions" && (
          <ul aria-label="Closed positions">
            {positions.map((p) => (
              <li key={p.id} className={row}>
                <div>
                  <b className="text-[14px]">{p.symbol}</b>{" "}
                  <span className={`text-[14px] font-semibold ${side(p.side)}`}>{p.side.toLowerCase()} {p.volume}</span>
                  <div className="text-[12px] text-muted">{p.open ?? "—"} → {p.close}</div>
                </div>
                <div className="text-right">
                  <b className={`text-[14px] ${signClass(p.net)}`}>{cash.text(p.net)}</b>
                  <div className="text-[12px] text-muted">{stamp(p.at)}</div>
                </div>
              </li>
            ))}
            {positions.length === 0 && empty("No closed positions in this period")}
          </ul>
        )}

        {view === "orders" && (
          <ul aria-label="Order history">
            {shownOrders.map((o) => (
              <li key={o.ticket} className={row}>
                <div>
                  <b className="text-[14px]">{o.symbol}</b>{" "}
                  <span className={`text-[14px] font-semibold ${side(o.type)}`}>{o.type.replace("_", " ").toLowerCase()}</span>
                  <div className="text-[12px] text-muted">{o.volume_initial} / {o.price_fill ? o.volume_initial : "0"} at {o.price_trigger ?? "market"}</div>
                </div>
                <div className="text-right">
                  <b className={`text-[14px] ${o.state === "FILLED" ? "text-buy" : "text-muted"}`}>{o.state.toLowerCase()}</b>
                  <div className="text-[12px] text-muted">{stamp(o.done_at ?? o.created_at)}</div>
                </div>
              </li>
            ))}
            {shownOrders.length === 0 && empty("No orders in this period")}
          </ul>
        )}

        {view === "deals" && (
          <ul aria-label="Deals">
            {dealRows.map(({ deal: d, line: l }, i) => d ? (
              <li key={`d${d.ticket}`} className={row}>
                <div>
                  <b className="text-[14px]">{d.symbol}</b>{" "}
                  <span className={`text-[14px] font-semibold ${side(d.side)}`}>{d.side.toLowerCase()}, {d.entry === "IN" ? "in" : "out"}</span>
                  <div className="text-[12px] text-muted">{d.volume} at {d.price}</div>
                </div>
                <div className="text-right">
                  <b className={`text-[14px] ${d.entry === "OUT" ? signClass(net(d).toFixed(2)) : ""}`}>{d.entry === "OUT" ? cash.text(net(d).toFixed(2)) : ""}</b>
                  <div className="text-[12px] text-muted">{stamp(d.executed_at)}</div>
                </div>
              </li>
            ) : (
              <li key={`l${l!.entry_id}-${i}`} className={row}>
                <div className="min-w-0">
                  <b className="text-[14px]">{l!.ledger === "CREDIT" ? "Credit" : "Balance"}</b>
                  <div className="truncate text-[12px] text-muted">{l!.description || l!.entry_type.replace(/_/g, " ").toLowerCase()}</div>
                </div>
                <div className="shrink-0 text-right">
                  <b className={`text-[14px] ${signClass(l!.amount)}`}>{cash.text(l!.amount)}</b>
                  <div className="text-[12px] text-muted">{stamp(l!.posted_at)}</div>
                </div>
              </li>
            ))}
            {dealRows.length === 0 && empty("No deals in this period")}
          </ul>
        )}

        <div className="p-2">
          {truncated && <p className="pb-1 text-warn">Only the latest {LIMIT} entries are loaded, so older totals may be incomplete.</p>}
          <Rows label="History summary" items={[
            ["Deposit", cash.text(sum.deposit)],
            ["Withdrawal", cash.text(sum.withdrawal), signClass(sum.withdrawal)],
            ["Profit", cash.text(sum.profit), signClass(sum.profit)],
            ["Swap", cash.text(sum.swap), signClass(sum.swap)],
            ["Commission", cash.text(sum.commission), signClass(sum.commission)],
            ["Balance", cash.text(balance)],
            ...(credit && !D(credit).isZero() ? [["Credit", cash.text(credit)] as [string, string]] : []),
          ]} />
        </div>
      </div>
    </div>
  );
}
