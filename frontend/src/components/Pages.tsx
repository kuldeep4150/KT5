/* The Orders, Portfolio and Funds screens of the top menu. */
import { useState } from "react";
import { D, money, signClass } from "../lib/num";
import { useTrading } from "../store/trading";
import { HistoryTab, OrdersTab, TradeTab } from "./Toolbox";

function Page({ title, tabs, children }: { title: string; tabs?: React.ReactNode; children: React.ReactNode }) {
  return (
    <section className="flex h-full flex-col bg-panel" aria-label={title}>
      <div className="flex shrink-0 flex-wrap items-center gap-3 border-b border-line px-3">
        <h1 className="py-2 text-sm font-semibold">{title}</h1>
        {tabs}
      </div>
      <div className="min-h-0 flex-1">{children}</div>
    </section>
  );
}

export function OrdersPage() {
  const [tab, setTab] = useState<"pending" | "completed" | "trades">("pending");
  const count = useTrading((s) => s.orders.length);
  const names = { pending: `Pending (${count})`, completed: "Completed", trades: "Trades" } as const;
  return (
    <Page title="Orders" tabs={
      <div role="tablist" className="flex">
        {(["pending", "completed", "trades"] as const).map((t) => (
          <button key={t} role="tab" aria-selected={tab === t} className={`tab ${tab === t ? "tab-on" : ""}`} onClick={() => setTab(t)}>{names[t]}</button>
        ))}
      </div>
    }>
      {tab === "pending" && <OrdersTab />}
      {/* the key gives each tab its own history view */}
      {tab === "completed" && <HistoryTab key="orders" views={["orders"]} />}
      {tab === "trades" && <HistoryTab key="deals" views={["deals"]} />}
    </Page>
  );
}

export function PortfolioPage() {
  const floating = useTrading((s) => s.state?.floating);
  return (
    <Page title="Portfolio" tabs={
      <span className="ml-auto py-2"><span className="text-muted">Unrealised profit and loss </span>
        <b className={`text-sm ${signClass(floating)}`}>{money(floating)}</b></span>
    }>
      <TradeTab />
    </Page>
  );
}

export function FundsPage() {
  const state = useTrading((s) => s.state);
  const cards: [string, string, string?][] = [
    ["Balance", money(state?.balance)],
    ["Credit", money(state?.credit)],
    ["Equity", money(state?.equity)],
    ["Used margin", money(state?.margin)],
    ["Available margin", money(state?.free_margin), state && D(state.free_margin).lt(0) ? "text-down" : ""],
    ["Margin level", state?.margin_level ? `${state.margin_level}%` : "—", state?.margin_call ? "text-warn" : ""],
    ["Unrealised P/L", money(state?.floating), signClass(state?.floating)],
  ];
  return (
    <Page title="Funds" tabs={<span className="ml-auto text-muted">{state?.currency}</span>}>
      <div className="flex h-full flex-col">
        <dl className="grid shrink-0 grid-cols-2 gap-2 border-b border-line bg-bg p-3 lg:grid-cols-4" aria-label="Funds summary">
          {cards.map(([label, value, cls]) => (
            <div key={label} className="rounded border border-line bg-panel px-3 py-2">
              <dt className="text-muted">{label}</dt>
              <dd className={`text-base font-semibold ${cls ?? ""}`}>{value}</dd>
            </div>
          ))}
        </dl>
        <div className="min-h-0 flex-1"><HistoryTab views={["balance"]} /></div>
      </div>
    </Page>
  );
}
