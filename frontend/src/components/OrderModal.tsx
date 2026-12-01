import { useEffect, useState } from "react";
import { api } from "../api/client";
import type { OrderCheck, OrderType, Spec } from "../api/types";
import { D, isNum, pips, stepVolume } from "../lib/num";
import { lotUnits } from "../lib/order";
import { useJournal } from "../store/journal";
import { useCash } from "../store/currency";
import { useMarket } from "../store/market";
import { usePrefs, type Kind } from "../store/prefs";
import { useTrading } from "../store/trading";
import { useUi } from "../store/ui";
import { Modal, Stepper, stepPrice } from "./ui";

export default function OrderModal() {
  const symbol = useUi((s) => s.orderSymbol);
  const spec = useMarket((s) => (symbol ? s.specs[symbol] : undefined));
  if (!symbol || !spec) return null;
  return <OrderForm key={symbol} symbol={symbol} spec={spec} />;
}

const KINDS: [Kind, string][] = [["MARKET", "Market"], ["LIMIT", "Limit"], ["STOP", "Stop"]];

/** Margin estimate from the server, refreshed shortly after the inputs settle. */
function useEstimate(login: number | null, symbol: string, type: OrderType, volume: string, price: string) {
  const [est, setEst] = useState<OrderCheck | null>(null);
  useEffect(() => {
    setEst(null);
    const pending = type.includes("_");
    if (login === null || !isNum(volume) || D(volume).lte(0) || (pending && (!isNum(price) || D(price).lte(0)))) return;
    let alive = true;
    let timer: ReturnType<typeof setTimeout>;
    const run = async () => {
      try {
        const r = await api.post<OrderCheck>(`/api/v1/accounts/${login}/orders/check`,
          { symbol, type, volume, price: pending ? price : undefined });
        if (alive) setEst(r);
      } catch {
        if (alive) setEst(null);
      }
      if (alive) timer = setTimeout(run, 2000);
    };
    timer = setTimeout(run, 300);
    return () => {
      alive = false;
      clearTimeout(timer);
    };
  }, [login, symbol, type, volume, price]);
  return est;
}

function OrderForm({ symbol, spec }: { symbol: string; spec: Spec }) {
  const symbols = useMarket((s) => s.symbols);
  const q = useMarket((s) => s.quotes[symbol]);
  const openOrder = useUi((s) => s.openOrder);
  const side = useUi((s) => s.orderSide);
  const lots = useUi((s) => s.lots);
  const setLots = useUi((s) => s.setLots);
  const { place, login, busy, state } = useTrading();
  const cent = useTrading((s) => s.accounts.find((a) => a.login === s.login)?.account_type === "CENT");
  const [kind, setKind] = useState<Kind>(() => usePrefs.getState().kind);
  const [price, setPrice] = useState("");
  const [sl, setSl] = useState("");
  const [tp, setTp] = useState("");
  const cash = useCash();
  const [deviation, setDeviation] = useState(""); // empty = the symbol's own default, applied by the server
  const [tif, setTif] = useState<"GTC" | "DAY">("GTC");
  const pending = kind !== "MARKET";
  const type: OrderType = pending ? `${side}_${kind}` as OrderType : side;
  const name = `${side === "BUY" ? "Buy" : "Sell"}${pending ? ` ${kind.toLowerCase()}` : ""}`;

  const est = useEstimate(login, symbol, type, lots, price);

  const volumeOk = isNum(lots) && D(lots).eq(D(stepVolume(lots, 0, spec)));
  const optional = (v: string) => v === "" || (isNum(v) && D(v).gt(0));
  const valid = volumeOk && optional(sl) && optional(tp) && (!pending || (isNum(price) && D(price).gt(0)));
  const live = q?.st === "OK";
  const canSend = valid && live && login !== null && !busy.order;

  const seed = q ? (side === "BUY" ? q.a : q.b) : "0";
  const units = lotUnits(lots, spec.contract_size, cent);

  const submit = async () => {
    const ok = await place({
      symbol, type, volume: lots,
      sl: sl || undefined, tp: tp || undefined,
      ...(pending
        ? { price, time_in_force: tif }
        : { price: side === "BUY" ? q!.a : q!.b, deviation: deviation === "" ? undefined : Number(deviation) }),
    });
    if (ok) openOrder(null);
  };

  /** Pip distance of a level from the price it will be measured against. */
  const distance = (level: string) => {
    if (!isNum(level) || !q) return <span>pips: —</span>;
    if (pending) return isNum(price) ? <span>{pips(price, level, spec.digits)} pips from order price</span> : <span>pips: —</span>;
    // a BUY closes at the bid, a SELL at the ask
    return <span>{pips(side === "BUY" ? q.b : q.a, level, spec.digits)} pips from market</span>;
  };

  const segment = (on: boolean) => `flex-1 rounded px-2 py-1.5 font-semibold ${on ? "" : "text-muted hover:text-ink"}`;
  const colour = side === "BUY" ? "bg-buy text-white" : "bg-sell text-white";

  return (
    <Modal title={`New order — ${symbol}`} onClose={() => openOrder(null)} width="max-w-lg">
      <div className="space-y-3">
        <div className={`flex flex-wrap items-center gap-2 rounded border p-2 ${side === "BUY" ? "border-buy/40 bg-buy/10" : "border-sell/40 bg-sell/10"}`}>
          <div role="group" aria-label="Side" className="flex w-44 rounded bg-panel p-0.5">
            {(["BUY", "SELL"] as const).map((s) => (
              <button key={s} type="button" aria-pressed={side === s} onClick={() => openOrder(symbol, s)}
                className={segment(side === s) + (side === s ? ` ${s === "BUY" ? "bg-buy" : "bg-sell"} text-white` : "")}>
                {s === "BUY" ? "Buy" : "Sell"}
              </button>
            ))}
          </div>
          <select className="field flex-1" aria-label="Symbol" value={symbol} onChange={(e) => openOrder(e.target.value)}>
            {symbols.map((s) => <option key={s}>{s}</option>)}
          </select>
          <span className={`rounded px-2 py-0.5 text-[11px] font-semibold ${live ? "bg-up/15 text-up" : "bg-warn/20 text-warn"}`}>
            {live ? "Live" : "Paused"}
          </span>
          <div className="w-full text-muted">{spec.description}</div>
        </div>

        <dl className="grid grid-cols-4 rounded border border-line bg-bg p-2 text-center" aria-label="Market prices">
          {([["Best bid", q?.b, "text-down"], ["Best ask", q?.a, "text-buy"], ["Spread", q?.sp, ""],
            ["Time (UTC)", q ? new Date(q.t).toISOString().slice(11, 19) : undefined, ""]] as const).map(([k, v, cls]) => (
            <div key={k}><dt className="text-[11px] text-muted">{k}</dt><dd className={`text-sm font-semibold ${cls}`}>{v ?? "—"}</dd></div>
          ))}
        </dl>

        <div>
          <span className="mb-1 block text-muted">Order type</span>
          <div role="tablist" aria-label="Order type" className="flex rounded bg-raised p-0.5">
            {KINDS.map(([k, label]) => (
              <button key={k} type="button" role="tab" aria-selected={kind === k} onClick={() => setKind(k)}
                className={segment(kind === k) + (kind === k ? ` ${colour}` : "")}>{label}</button>
            ))}
          </div>
        </div>

        <div className="grid grid-cols-2 gap-2">
          <div>
            <Stepper label={`Volume (lots ${spec.volume_min}–${spec.volume_max})`} value={lots} onChange={setLots}
              onStep={(d) => setLots(stepVolume(lots, d, spec))} />
            <p className="mt-1 text-[11px] text-muted">{units ? `${units} ${spec.base_currency} units` : "units: —"}</p>
          </div>
          {pending ? (
            // the client's own limit/stop price: nothing shown here follows the market
            <Stepper label="Price" value={price} onChange={setPrice} placeholder="Enter price"
              onStep={(d) => setPrice(stepPrice(price, d, seed, spec.digits))} />
          ) : (
            <label><span className="mb-1 block text-muted">Max deviation (points)</span>
              <input className="field" inputMode="numeric" value={deviation} placeholder={`${spec.max_deviation_points ?? "symbol"} (default)`}
                onChange={(e) => setDeviation(e.target.value.replace(/\D/g, ""))} />
            </label>
          )}
        </div>
        {!volumeOk && <p className="text-down">Volume must be {spec.volume_min}–{spec.volume_max} in steps of {spec.volume_step}.</p>}

        <div className="grid grid-cols-2 gap-2">
          {([["Stop Loss", sl, setSl], ["Take Profit", tp, setTp]] as const).map(([label, v, setV]) => (
            <div key={label}>
              <Stepper label={label} value={v} onChange={setV} placeholder="none"
                onStep={(d) => setV(stepPrice(v, d, pending && isNum(price) ? price : (q?.b ?? "0"), spec.digits))} />
              <p className="mt-1 text-[11px] text-muted">{distance(v)}</p>
            </div>
          ))}
        </div>

        {pending && (
          <label className="block"><span className="mb-1 block text-muted">Expiry</span>
            <select className="field" value={tif} onChange={(e) => setTif(e.target.value as "GTC" | "DAY")}>
              <option value="GTC">Good till cancelled</option>
              <option value="DAY">Today (UTC)</option>
            </select>
          </label>
        )}

        {!live && <p className="text-warn">No live price ({q?.st ?? "no quote"}): trading is paused for this symbol.</p>}

        <div className="flex flex-wrap items-end justify-between gap-3 border-t border-line pt-3">
          <dl aria-label="Estimated margin">
            <div className="flex gap-2">
              <dt className="text-muted">Required</dt>
              <dd className={est && !est.ok ? "text-down" : "font-semibold"}>
                {!est ? "—" : est.margin === null ? est.message
                  : `${cash.text(est.margin)} ${cash.unit} · 1:${est.leverage}` +
                    (Number(est.commission) ? ` · fee ${cash.text(est.commission)}` : "") +
                    (est.ok ? "" : ` · ${est.error === "NOT_ENOUGH_MONEY" ? "not enough money" : est.message}`)}
              </dd>
            </div>
            <div className="flex gap-2">
              <dt className="text-muted">Available</dt>
              <dd className="font-semibold text-up">{cash.text(state?.free_margin)} {cash.unit}</dd>
            </div>
          </dl>
          <div className="flex gap-2">
            <button className="btn px-4 py-2" onClick={() => openOrder(null)}>Cancel</button>
            <button className={`rounded px-5 py-2 text-sm font-bold disabled:opacity-40 ${colour}`} disabled={!canSend} onClick={submit}>
              {name} {pending ? (price || "") : (side === "BUY" ? q?.a : q?.b)}
            </button>
          </div>
        </div>
        <LastError />
      </div>
    </Modal>
  );
}

/** The latest trade failure, shown inside the window so a rejection is never missed. */
function LastError() {
  const [openedAt] = useState(() => Date.now()); // only failures from THIS window, not an earlier one
  const last = useJournal((s) => s.entries.find((e) => e.source === "Trade"));
  return last?.level === "error" && last.time >= openedAt
    ? <p role="alert" className="text-down">{last.message}</p>
    : null;
}
