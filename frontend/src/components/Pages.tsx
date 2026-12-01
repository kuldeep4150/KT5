/* The Orders, Portfolio and Funds screens of the top menu. */
import { useState } from "react";
import { D, signClass } from "../lib/num";
import { useCash } from "../store/currency";
import { useTrading } from "../store/trading";
import { Modal, Stats } from "./ui";
import { AddFunds, MyDeposits } from "./Deposits";
import { HistoryTab, OrdersTab, TradeTab } from "./Toolbox";
import { Transfer, useWallet, WalletCard, WalletHistory } from "./Wallet";
import { MyWithdrawals, Withdraw } from "./Withdrawals";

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
  const cash = useCash();
  const state = useTrading((s) => s.state);
  const positions = useTrading((s) => s.positions);
  const close = useTrading((s) => s.close);
  const [picked, setPicked] = useState<number[]>([]);
  const [asking, setAsking] = useState<number[] | null>(null); // the tickets named in the question
  const [closing, setClosing] = useState(false);
  const chosen = positions.filter((p) => picked.includes(p.ticket)); // closed ones drop out by themselves
  const named = positions.filter((p) => asking?.includes(p.ticket));

  const closeNamed = async () => {
    const tickets = asking ?? [];
    setAsking(null);
    setClosing(true);
    // one after another, each as an ordinary close with its own journal line; only what was confirmed
    for (const ticket of tickets) {
      const p = useTrading.getState().positions.find((x) => x.ticket === ticket);
      if (p) await close(p);
    }
    setPicked([]);
    setClosing(false);
  };

  return (
    <Page title="Portfolio" tabs={
      <span className="ml-auto py-1.5">
        <button className="rounded bg-sell px-3 py-1 font-semibold text-white disabled:opacity-40" disabled={!chosen.length || closing}
          onClick={() => setAsking(chosen.map((p) => p.ticket))}>
          {closing ? "Closing…" : `Close selected (${chosen.length})`}
        </button>
      </span>
    }>
      <div className="flex h-full flex-col">
        <Stats label="Portfolio summary" items={[
          ["Open positions", String(positions.length)],
          ["Unrealised P/L", cash.text(state?.floating), signClass(state?.floating)],
          ["Used margin", cash.text(state?.margin)],
          ["Equity", cash.text(state?.equity)],
        ]} />
        <div className="min-h-0 flex-1">
          <TradeTab selection={{
            picked,
            toggle: (t) => setPicked((v) => (v.includes(t) ? v.filter((x) => x !== t) : [...v, t])),
            all: setPicked,
          }} />
        </div>
      </div>
      {asking && (
        <Modal title={`Close ${named.length} position${named.length === 1 ? "" : "s"}`} onClose={() => setAsking(null)}>
          <ul className="mb-3 space-y-1">
            {named.map((p) => (
              <li key={p.ticket} className="flex justify-between gap-3">
                <span>#{p.ticket} {p.side} {p.volume} {p.symbol}</span><b className={signClass(p.profit)}>{cash.text(p.profit)}</b>
              </li>
            ))}
          </ul>
          <p className="mb-3 text-muted">Each closes at the market price, which may differ from the figure shown.</p>
          <div className="flex justify-end gap-2">
            <button className="btn" onClick={() => setAsking(null)}>Cancel</button>
            <button className="rounded bg-sell px-4 py-1 font-semibold text-white disabled:opacity-40" disabled={!named.length}
              onClick={() => void closeNamed()}>Close now</button>
          </div>
        </Modal>
      )}
    </Page>
  );
}

export function FundsPage() {
  const cash = useCash();
  const state = useTrading((s) => s.state);
  const login = useTrading((s) => s.login);
  const [tab, setTab] = useState<"wallet" | "history" | "deposits" | "withdrawals">("wallet");
  const [open, setOpen] = useState<"add" | "withdraw" | "transfer" | null>(null);
  const [sent, setSent] = useState(0); // goes up after every change, so the lists reload
  const { wallet, error } = useWallet(sent);
  const changed = () => setSent((n) => n + 1);
  const close = () => setOpen(null);
  return (
    <Page title="Funds" tabs={
      <div role="tablist" className="flex">
        {([["wallet", "Wallet history"], ["history", "Account history"], ["deposits", "My deposits"], ["withdrawals", "My withdrawals"]] as const).map(([id, label]) => (
          <button key={id} role="tab" aria-selected={tab === id} className={`tab ${tab === id ? "tab-on" : ""}`} onClick={() => setTab(id)}>{label}</button>
        ))}
      </div>
    }>
      <div className="flex h-full flex-col overflow-auto">
        <WalletCard wallet={wallet} error={error} onAdd={() => setOpen("add")} onWithdraw={() => setOpen("withdraw")} onTransfer={() => setOpen("transfer")} />
        <h2 className="px-3 pt-3 text-sm font-semibold">{login === null ? "No trading account yet" : `Trading account ${login} (${cash.unit})`}</h2>
        <Stats label="Funds summary" items={[
          ["Balance", cash.text(state?.balance)],
          ["Credit", cash.text(state?.credit)],
          ["Equity", cash.text(state?.equity)],
          ["Used margin", cash.text(state?.margin)],
          ["Available margin", cash.text(state?.free_margin), state && D(state.free_margin).lt(0) ? "text-down" : ""],
          ["Margin level", state?.margin_level ? `${state.margin_level}%` : "—", state?.margin_call ? "text-warn" : ""],
          ["Unrealised P/L", cash.text(state?.floating), signClass(state?.floating)],
        ]} />
        <div className="min-h-[10rem] flex-1">
          {tab === "wallet" && <WalletHistory wallet={wallet} error={error} />}
          {tab === "history" && <HistoryTab key={sent} views={["balance"]} />}
          {tab === "deposits" && <MyDeposits version={sent} />}
          {tab === "withdrawals" && <MyWithdrawals version={sent} />}
        </div>
      </div>
      {open === "transfer" && <Transfer balance={wallet?.balance ?? "0.00"} onClose={close} onDone={changed} />}
      {open === "withdraw" && <Withdraw balance={wallet?.balance ?? "0.00"} onClose={close} onSent={() => { setTab("withdrawals"); changed(); }} />}
      {open === "add" && <AddFunds onClose={close} onSent={() => { setTab("deposits"); changed(); }} />}
    </Page>
  );
}
