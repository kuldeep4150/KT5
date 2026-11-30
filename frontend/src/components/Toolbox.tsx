import { useEffect, useState } from "react";
import { api } from "../api/client";
import type { Deal, LedgerLine, Order, Position } from "../api/types";
import { D, money, signClass } from "../lib/num";
import { useJournal } from "../store/journal";
import { useMarket } from "../store/market";
import { useTrading } from "../store/trading";
import { useUi } from "../store/ui";

type Tab = "trade" | "orders" | "history" | "journal";
const time = (iso: string | number) => new Date(iso).toISOString().slice(0, 19).replace("T", " ");

export default function Toolbox() {
  const [tab, setTab] = useState<Tab>("trade");
  const nPos = useTrading((s) => s.positions.length);
  const nOrd = useTrading((s) => s.orders.length);
  const tabs: [Tab, string][] = [["trade", `Trade (${nPos})`], ["orders", `Pending Orders (${nOrd})`], ["history", "History"], ["journal", "Journal"]];
  return (
    <div className="flex h-full flex-col bg-panel">
      <div role="tablist" className="flex shrink-0 border-b border-line">
        {tabs.map(([id, label]) => (
          <button key={id} role="tab" aria-selected={tab === id} className={`tab ${tab === id ? "tab-on" : ""}`} onClick={() => setTab(id)}>
            {label}
          </button>
        ))}
      </div>
      <div className="min-h-0 flex-1">
        {tab === "trade" && <TradeTab />}
        {tab === "orders" && <OrdersTab />}
        {tab === "history" && <HistoryTab />}
        {tab === "journal" && <JournalTab />}
      </div>
    </div>
  );
}

function Table({ head, children, label }: { head: React.ReactNode[]; children: React.ReactNode; label: string }) {
  return (
    <table className="w-full border-collapse" aria-label={label}>
      <thead><tr>{head.map((h, i) => <th key={i} className="th">{h}</th>)}</tr></thead>
      <tbody>{children}</tbody>
    </table>
  );
}
const Empty = ({ cols, text }: { cols: number; text: string }) => (
  <tr><td colSpan={cols} className="p-4 text-center text-muted">{text}</td></tr>
);

/** Ticking rows, for closing several positions together (Portfolio screen). */
export interface Selection { picked: number[]; toggle(ticket: number): void; all(tickets: number[]): void }

export function TradeTab({ selection }: { selection?: Selection }) {
  const positions = useTrading((s) => s.positions);
  const state = useTrading((s) => s.state);
  const columns = ["Ticket", "Time (UTC)", "Type", "Lots", "Symbol", "Open Price", "Current", "S / L", "T / P", "Swap", "Profit", ""];
  const every = positions.length > 0 && positions.every((p) => selection?.picked.includes(p.ticket));
  const head: React.ReactNode[] = !selection ? columns : [
    <input key="all" type="checkbox" aria-label="Select all positions" checked={every}
      onChange={() => selection.all(every ? [] : positions.map((p) => p.ticket))} />,
    ...columns,
  ];
  const level = state?.margin_level;
  const Item = ({ label, value, cls = "" }: { label: string; value: string; cls?: string }) => (
    <span className="whitespace-nowrap"><span className="text-muted">{label}: </span><b className={cls}>{value}</b></span>
  );
  return (
    <div className="flex h-full flex-col">
      <div className="min-h-0 flex-1 overflow-auto">
        <Table head={head} label="Open positions">
          {positions.map((p) => <PositionRow key={p.ticket} p={p} selection={selection} />)}
          {positions.length === 0 && <Empty cols={head.length} text="No open positions" />}
        </Table>
      </div>
      {/* the Portfolio screen has these figures at the top; the missing-price warning stays everywhere */}
      <div className={`shrink-0 flex-wrap gap-x-5 gap-y-1 border-t border-line bg-raised px-3 py-1.5 ${selection && state?.complete !== false ? "hidden" : "flex"}`} aria-label="Account summary">
        <Item label="Balance" value={money(state?.balance)} />
        {state && !D(state.credit).isZero() && <Item label="Credit" value={money(state.credit)} />}
        <Item label="Equity" value={money(state?.equity)} />
        <Item label="Margin" value={money(state?.margin)} />
        <Item label="Free Margin" value={money(state?.free_margin)} cls={state ? signClass(state.free_margin) : ""} />
        <Item label="Margin Level" value={level ? `${level}%` : "—"} cls={state?.margin_call ? "text-warn" : ""} />
        <span className="ml-auto"><Item label="Total P/L" value={money(state?.floating)} cls={signClass(state?.floating)} /> <span className="text-muted">{state?.currency}</span></span>
        {state && !state.complete && <span className="text-warn">Some positions have no price ({state.unpriced.join(", ")}): totals are partial</span>}
      </div>
    </div>
  );
}

function PositionRow({ p, selection }: { p: Position; selection?: Selection }) {
  const [confirm, setConfirm] = useState(false);
  const oneClick = useUi((s) => s.oneClick);
  const edit = useUi((s) => s.editPosition);
  const select = useMarket((s) => s.select);
  const close = useTrading((s) => s.close);
  const busy = useTrading((s) => s.busy[`pos:${p.ticket}`]);
  useEffect(() => {
    if (!confirm) return;
    const t = setTimeout(() => setConfirm(false), 5000);
    return () => clearTimeout(t);
  }, [confirm]);
  return (
    <tr className="cursor-pointer border-b border-line/50 hover:bg-raised" data-ticket={p.ticket}
      onClick={() => select(p.symbol)} onDoubleClick={() => edit(p.ticket)} title="Double-click to modify or partially close">
      {selection && (
        <td className="td" onClick={(e) => e.stopPropagation()} onDoubleClick={(e) => e.stopPropagation()}>
          <input type="checkbox" aria-label={`Select position ${p.ticket}`} checked={selection.picked.includes(p.ticket)}
            onChange={() => selection.toggle(p.ticket)} />
        </td>
      )}
      <td className="td">{p.ticket}</td>
      <td className="td text-muted">{time(p.opened_at)}</td>
      <td className={`td font-semibold ${p.side === "BUY" ? "text-buy" : "text-down"}`}>{p.side}</td>
      <td className="td">{p.volume}</td>
      <td className="td">{p.symbol}</td>
      <td className="td">{p.price_open}</td>
      <td className="td">{p.price_current ?? "—"}</td>
      <td className="td">{p.sl ?? "—"}</td>
      <td className="td">{p.tp ?? "—"}</td>
      <td className={`td ${signClass(p.swap)}`}>{money(p.swap)}</td>
      <td className={`td font-semibold ${signClass(p.profit)}`}>{money(p.profit)}</td>
      <td className="td" onClick={(e) => e.stopPropagation()} onDoubleClick={(e) => e.stopPropagation()}>
        <button className="btn px-1.5 py-0" aria-label={`Modify position ${p.ticket}`} onClick={() => edit(p.ticket)}>✎</button>{" "}
        <button className={`btn px-1.5 py-0 ${confirm ? "border-down bg-sell text-white" : ""}`} disabled={busy}
          aria-label={confirm ? `Confirm close position ${p.ticket}` : `Close position ${p.ticket}`}
          onClick={() => { if (oneClick || confirm) { setConfirm(false); void close(p); } else setConfirm(true); }}>
          {confirm ? "Close?" : "✕"}
        </button>
      </td>
    </tr>
  );
}

export function OrdersTab() {
  const orders = useTrading((s) => s.orders);
  const busy = useTrading((s) => s.busy);
  const cancel = useTrading((s) => s.cancelOrder);
  const edit = useUi((s) => s.editPending);
  const quotes = useMarket((s) => s.quotes);
  const head = ["Ticket", "Placed (UTC)", "Type", "Lots", "Symbol", "Price", "Market", "S / L", "T / P", "Expiry", ""];
  const market = (o: Order) => (o.type.startsWith("BUY") ? quotes[o.symbol]?.a : quotes[o.symbol]?.b) ?? "—";
  return (
    <div className="h-full overflow-auto">
      <Table head={head} label="Pending orders">
        {orders.map((o) => (
          <tr key={o.ticket} className="cursor-pointer border-b border-line/50 hover:bg-raised" onDoubleClick={() => edit(o.ticket)}>
            <td className="td">{o.ticket}</td>
            <td className="td text-muted">{time(o.created_at)}</td>
            <td className="td font-semibold">{o.type.replace("_", " ")}</td>
            <td className="td">{o.volume_initial}</td>
            <td className="td">{o.symbol}</td>
            <td className="td">{o.price_trigger}</td>
            <td className="td text-muted">{market(o)}</td>
            <td className="td">{o.sl ?? "—"}</td>
            <td className="td">{o.tp ?? "—"}</td>
            <td className="td">{o.time_in_force}</td>
            <td className="td" onDoubleClick={(e) => e.stopPropagation()}>
              <button className="btn px-1.5 py-0" aria-label={`Modify order ${o.ticket}`} onClick={() => edit(o.ticket)}>✎</button>{" "}
              <button className="btn px-1.5 py-0" aria-label={`Cancel order ${o.ticket}`} disabled={busy[`ord:${o.ticket}`]} onClick={() => cancel(o.ticket)}>✕</button>
            </td>
          </tr>
        ))}
        {orders.length === 0 && <Empty cols={head.length} text="No pending orders" />}
      </Table>
    </div>
  );
}

export type View = "deals" | "orders" | "balance";
const PERIODS = { today: "Today", week: "Last 7 days", all: "All" } as const;
type Period = keyof typeof PERIODS;

function since(period: Period): number {
  if (period === "all") return 0;
  const today = new Date().setUTCHours(0, 0, 0, 0);
  return period === "today" ? today : today - 6 * 86_400_000;
}

export function HistoryTab({ views = ["deals", "orders", "balance"] }: { views?: View[] }) {
  const login = useTrading((s) => s.login);
  const dealCount = useTrading((s) => s.deals[0]?.ticket);
  const [view, setView] = useState<View>(views[0]);
  const [period, setPeriod] = useState<Period>("all");
  const [symbol, setSymbol] = useState("");
  const [deals, setDeals] = useState<Deal[]>([]);
  const [orders, setOrders] = useState<Order[]>([]);
  const [ledger, setLedger] = useState<LedgerLine[]>([]);
  const [error, setError] = useState("");
  const symbols = useMarket((s) => s.symbols);

  useEffect(() => {
    if (login === null) return;
    let alive = true;
    const base = `/api/v1/accounts/${login}`;
    const load = view === "deals" ? api.get<Deal[]>(`${base}/deals?limit=500`).then((r) => alive && setDeals(r))
      : view === "orders" ? api.get<Order[]>(`${base}/orders?active=false&limit=500`).then((r) => alive && setOrders(r))
      : api.get<LedgerLine[]>(`${base}/ledger?limit=500`).then((r) => alive && setLedger(r));
    load.then(() => alive && setError("")).catch((e) => alive && setError(String(e.message ?? e)));
    return () => { alive = false; };
  }, [login, view, dealCount]);

  const from = since(period);
  const keep = (at: string, s?: string) => Date.parse(at) >= from && (!symbol || s === symbol);
  const shownDeals = deals.filter((d) => keep(d.executed_at, d.symbol));
  const total = shownDeals.reduce((a, d) => a.plus(d.profit).plus(d.swap).minus(d.commission), D(0)).toFixed(2);

  return (
    <div className="flex h-full flex-col">
      <div className="flex shrink-0 flex-wrap items-center gap-2 border-b border-line px-2 py-1">
        {views.length > 1 && views.map((v) => (
          <button key={v} className={`btn capitalize ${view === v ? "border-accent" : ""}`} aria-pressed={view === v} onClick={() => setView(v)}>{v}</button>
        ))}
        <select className="field w-auto" aria-label="Period" value={period} onChange={(e) => setPeriod(e.target.value as Period)}>
          {Object.entries(PERIODS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
        {view !== "balance" && (
          <select className="field w-auto" aria-label="Symbol filter" value={symbol} onChange={(e) => setSymbol(e.target.value)}>
            <option value="">All symbols</option>
            {symbols.map((s) => <option key={s}>{s}</option>)}
          </select>
        )}
        {view === "deals" && (
          <span className="ml-auto" aria-label="Realized result">
            {deals.length >= 500 && <span className="mr-2 text-warn">Latest 500 deals only</span>}
            Realized (profit + swap − commission): <b className={signClass(total)}>{money(total)}</b>
          </span>
        )}
        {error && <span className="text-down">{error}</span>}
      </div>
      <div className="min-h-0 flex-1 overflow-auto">
        {view === "deals" && (
          <Table label="Deal history" head={["Deal", "Time (UTC)", "Entry", "Type", "Lots", "Symbol", "Price", "Position", "Reason", "Commission", "Swap", "Profit"]}>
            {shownDeals.map((d) => (
              <tr key={d.ticket} className="border-b border-line/50">
                <td className="td">{d.ticket}</td><td className="td text-muted">{time(d.executed_at)}</td><td className="td">{d.entry}</td>
                <td className={`td ${d.side === "BUY" ? "text-buy" : "text-down"}`}>{d.side}</td><td className="td">{d.volume}</td>
                <td className="td">{d.symbol}</td><td className="td">{d.price}</td><td className="td">{d.position_ticket}</td>
                <td className="td">{d.reason}</td><td className="td">{money(d.commission)}</td><td className="td">{money(d.swap)}</td>
                <td className={`td ${signClass(d.profit)}`}>{money(d.profit)}</td>
              </tr>
            ))}
            {shownDeals.length === 0 && <Empty cols={12} text="No deals in this period" />}
          </Table>
        )}
        {view === "orders" && (
          <Table label="Order history" head={["Order", "Done (UTC)", "Type", "Lots", "Symbol", "Fill price", "State", "Reason", "Details"]}>
            {orders.filter((o) => keep(o.done_at ?? o.created_at, o.symbol)).map((o) => (
              <tr key={o.ticket} className="border-b border-line/50">
                <td className="td">{o.ticket}</td><td className="td text-muted">{time(o.done_at ?? o.created_at)}</td>
                <td className="td">{o.action === "CLOSE" ? `CLOSE (${o.type})` : o.type.replace("_", " ")}</td>
                <td className="td">{o.volume_initial}</td><td className="td">{o.symbol}</td><td className="td">{o.price_fill ?? "—"}</td>
                <td className={`td ${o.state === "REJECTED" ? "text-down" : ""}`}>{o.state}</td><td className="td">{o.reason}</td>
                <td className="td text-muted">{o.reject_message ?? ""}</td>
              </tr>
            ))}
            {orders.length === 0 && <Empty cols={9} text="No orders yet" />}
          </Table>
        )}
        {view === "balance" && (
          <Table label="Balance history" head={["Entry", "Time (UTC)", "Type", "Ledger", "Amount", "After", "Description"]}>
            {ledger.filter((l) => keep(l.posted_at)).map((l, i) => (
              <tr key={`${l.entry_id}-${i}`} className="border-b border-line/50">
                <td className="td">{l.entry_id}</td><td className="td text-muted">{time(l.posted_at)}</td><td className="td">{l.entry_type}</td>
                <td className="td">{l.ledger}</td><td className={`td ${signClass(l.amount)}`}>{money(l.amount)}</td>
                <td className="td">{money(l.balance_after)}</td><td className="td text-muted">{l.description}</td>
              </tr>
            ))}
            {ledger.length === 0 && <Empty cols={7} text="No money movements yet" />}
          </Table>
        )}
      </div>
    </div>
  );
}

function JournalTab() {
  const entries = useJournal((s) => s.entries);
  const tone = { info: "text-muted", ok: "text-up", warn: "text-warn", error: "text-down" };
  return (
    <div className="h-full overflow-auto font-mono" aria-label="Journal" role="log">
      {entries.map((e) => (
        <div key={e.id} className="flex gap-3 border-b border-line/40 px-2 py-0.5">
          <span className="shrink-0 text-muted">{new Date(e.time).toISOString().slice(11, 23)}</span>
          <span className="w-20 shrink-0">{e.source}</span>
          <span className={tone[e.level]}>{e.message}</span>
        </div>
      ))}
      {entries.length === 0 && <p className="p-4 text-center text-muted">Nothing yet</p>}
    </div>
  );
}
