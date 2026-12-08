/* Trade screen: the account's figures, open positions and pending orders as cards. */
import { signClass } from "../lib/num";
import { useCash } from "../store/currency";
import { useMarket } from "../store/market";
import { useTrading } from "../store/trading";
import { useUi } from "../store/ui";
import { Stats } from "../components/ui";
import { useFund } from "../components/Wallet";
import { SwipeAction } from "./parts";

export default function MobileTrade() {
  const cash = useCash();
  const login = useTrading((s) => s.login);
  const accounts = useTrading((s) => s.accounts);
  const state = useTrading((s) => s.state);
  const positions = useTrading((s) => s.positions);
  const orders = useTrading((s) => s.orders);
  const busy = useTrading((s) => s.busy);
  const close = useTrading((s) => s.close);
  const cancel = useTrading((s) => s.cancelOrder);
  const quotes = useMarket((s) => s.quotes);
  const account = accounts.find((a) => a.login === login);
  const level = state?.margin_level;
  const fund = useFund();

  return (
    <div className="h-full space-y-1.5 overflow-auto bg-bg p-1.5">
      <div className="flex items-center justify-between gap-2">
        <div>
          <div className="text-[14px] font-bold">{account ? `Account ${account.login}` : "No account yet"}</div>
          {account && <div className="text-muted">{account.account_type === "CENT" ? "Cent" : "Standard"} · {cash.unit} · 1:{account.leverage}</div>}
        </div>
        <button className="btn-primary px-3 py-1.5 text-[13px]" disabled={login === null}
          onClick={() => useUi.getState().openOrder(useMarket.getState().selected, "BUY")}>+ New order</button>
      </div>

      {state?.margin_call && (
        <div role="alert" className="rounded-lg bg-warn px-3 py-2 font-bold text-bg">MARGIN CALL {level}%</div>
      )}
      {account && !account.trade_allowed && <div className="rounded-lg bg-raised px-3 py-2 text-warn">Trading is disabled on this account</div>}

      <div className="-mx-2 -my-1"><Stats label="Account summary" items={[
        ["Available fund", cash.text(fund.total)],
        ["Equity", cash.text(fund.equity)],
        ["Margin", cash.text(state?.margin)],
        ["Free margin", cash.text(fund.free), state ? signClass(state.free_margin) : ""],
        ["Margin level", level ? `${level}%` : "—", state?.margin_call ? "text-warn" : ""],
        ["Profit / Loss", cash.text(state?.floating), signClass(state?.floating)],
      ]} /></div>
      {state && !state.complete && <p className="text-warn">Some positions have no price ({state.unpriced.join(", ")}): totals are partial.</p>}

      <h2 className="pt-1 text-[13px] font-semibold uppercase tracking-wide text-muted">Positions ({positions.length}) <span className="font-normal normal-case tracking-normal">· swipe left to close</span></h2>
      <ul className="space-y-1.5" aria-label="Open positions">
        {positions.map((p) => (
          <li key={p.ticket} data-ticket={p.ticket}>
            <SwipeAction label="Close" disabled={busy[`pos:${p.ticket}`]} onSwipe={() => void close(p)}>
            <div className="rounded-lg border border-line bg-panel px-2 py-1.5">
            <div className="flex items-start justify-between gap-2">
              <div>
                <b className="text-[14px]">{p.symbol}</b>{" "}
                <span className={`font-semibold ${p.side === "BUY" ? "text-buy" : "text-down"}`}>{p.side.toLowerCase()} {p.volume}</span>
              </div>
              <b className={`text-[14px] ${signClass(p.profit)}`}>{cash.text(p.profit)}</b>
            </div>
            <div className="mt-0.5 text-[13px]">{p.price_open} → {p.price_current ?? "—"}</div>
            <div className="text-[11px] text-muted">#{p.ticket} · S/L {p.sl ?? "—"} · T/P {p.tp ?? "—"}{p.swap !== "0.00" ? ` · swap ${cash.text(p.swap)}` : ""}</div>
            <div className="mt-1 flex gap-1.5">
              <button className="btn flex-1 py-1.5 text-[12px]" onClick={() => useUi.getState().editPosition(p.ticket)}>Modify</button>
              <button className="btn flex-1 py-1.5 text-[12px]" disabled={busy[`pos:${p.ticket}`]} onClick={() => void close(p)}>Close</button>
            </div>
            </div>
            </SwipeAction>
          </li>
        ))}
        {positions.length === 0 && <li className="rounded-xl border border-dashed border-line p-4 text-center text-muted">No open positions</li>}
      </ul>

      <h2 className="pt-1 text-[13px] font-semibold uppercase tracking-wide text-muted">Pending orders ({orders.length})</h2>
      <ul className="space-y-1.5" aria-label="Pending orders">
        {orders.map((o) => {
          const market = (o.type.startsWith("BUY") ? quotes[o.symbol]?.a : quotes[o.symbol]?.b) ?? "—";
          return (
            <li key={o.ticket} className="rounded-lg border border-line bg-panel p-2">
              <div className="flex items-start justify-between gap-2">
                <div><b className="text-[14px]">{o.symbol}</b> <span className="font-semibold">{o.type.replace("_", " ").toLowerCase()} {o.volume_initial}</span></div>
                <b className="text-[14px]">{o.price_trigger}</b>
              </div>
              <div className="text-[11px] text-muted">#{o.ticket} · market {market} · S/L {o.sl ?? "—"} · T/P {o.tp ?? "—"} · {o.time_in_force}</div>
              <div className="mt-1.5 flex gap-2">
                <button className="btn flex-1 py-2 text-[13px]" onClick={() => useUi.getState().editPending(o.ticket)}>Modify</button>
                <button className="btn flex-1 py-2 text-[13px]" disabled={busy[`ord:${o.ticket}`]} onClick={() => void cancel(o.ticket)}>Cancel</button>
              </div>
            </li>
          );
        })}
        {orders.length === 0 && <li className="rounded-xl border border-dashed border-line p-4 text-center text-muted">No pending orders</li>}
      </ul>
    </div>
  );
}
