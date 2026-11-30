import { useEffect, useState } from "react";
import { api } from "../api/client";
import type { OrderCheck, OrderType, Spec } from "../api/types";
import { D, isNum, money, pips, stepVolume } from "../lib/num";
import { useJournal } from "../store/journal";
import { useMarket } from "../store/market";
import { useTrading } from "../store/trading";
import { useUi } from "../store/ui";
import { Modal, Stepper, stepPrice } from "./ui";

export default function OrderModal() {
  const symbol = useUi((s) => s.orderSymbol);
  const spec = useMarket((s) => (symbol ? s.specs[symbol] : undefined));
  if (!symbol || !spec) return null;
  return <OrderForm key={symbol} symbol={symbol} spec={spec} />;
}

const PENDING: OrderType[] = ["BUY_LIMIT", "SELL_LIMIT", "BUY_STOP", "SELL_STOP"];

/** Margin estimate from the server, refreshed shortly after the inputs settle. */
function useEstimate(login: number | null, symbol: string, type: OrderType, volume: string, price: string) {
  const [est, setEst] = useState<OrderCheck | null>(null);
  useEffect(() => {
    setEst(null);
    const pending = PENDING.includes(type);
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
  const lots = useUi((s) => s.lots);
  const setLots = useUi((s) => s.setLots);
  const { place, login, busy, state } = useTrading();
  const [tab, setTab] = useState<"market" | "pending">("market");
  const [type, setType] = useState<OrderType>("BUY_LIMIT");
  const [price, setPrice] = useState("");
  const [sl, setSl] = useState("");
  const [tp, setTp] = useState("");
  const [deviation, setDeviation] = useState(""); // empty = the symbol's own default, applied by the server
  const [tif, setTif] = useState<"GTC" | "DAY">("GTC");
  const pending = tab === "pending";

  const buy = useEstimate(login, symbol, pending ? type : "BUY", lots, price);
  const sell = useEstimate(pending ? null : login, symbol, "SELL", lots, "");

  const volumeOk = isNum(lots) && D(lots).eq(D(stepVolume(lots, 0, spec)));
  const optional = (v: string) => v === "" || (isNum(v) && D(v).gt(0));
  const valid = volumeOk && optional(sl) && optional(tp) && (!pending || (isNum(price) && D(price).gt(0)));
  const live = q?.st === "OK";
  const canSend = valid && live && login !== null && !busy.order;

  const seed = q ? (type.startsWith("BUY") ? q.a : q.b) : "0";

  const submit = async (side: OrderType) => {
    const ok = await place({
      symbol, type: side, volume: lots,
      sl: sl || undefined, tp: tp || undefined,
      ...(pending
        ? { price, time_in_force: tif }
        : { price: side === "BUY" ? q!.a : q!.b, deviation: deviation === "" ? undefined : Number(deviation) }),
    });
    if (ok) openOrder(null);
  };

  /** Pip distance of a level from the price(s) it will be measured against. */
  const distance = (level: string) => {
    if (!isNum(level) || !q) return <span>pips: —</span>;
    if (pending) return isNum(price) ? <span>{pips(price, level, spec.digits)} pips from order price</span> : <span>pips: —</span>;
    // a BUY closes at the bid, a SELL at the ask
    return <span>Buy: {pips(q.b, level, spec.digits)} pips · Sell: {pips(q.a, level, spec.digits)} pips</span>;
  };

  const margin = (e: OrderCheck | null, label: string) => (
    <div className="flex justify-between gap-2">
      <span className="text-muted">{label}</span>
      <span className={e && !e.ok ? "text-down" : ""}>
        {!e ? "—" : e.margin === null ? e.message
          : `${money(e.margin)} ${state?.currency ?? ""} · 1:${e.leverage}` +
            (Number(e.commission) ? ` · fee ${money(e.commission)}` : "") +
            (e.ok ? "" : ` · ${e.error === "NOT_ENOUGH_MONEY" ? "not enough money" : e.message}`)}
      </span>
    </div>
  );

  return (
    <Modal title={`New order — ${symbol}`} onClose={() => openOrder(null)}>
      <div className="space-y-3">
        <div className="flex items-end gap-2">
          <label className="flex-1"><span className="mb-1 block text-muted">Symbol</span>
            <select className="field" value={symbol} onChange={(e) => openOrder(e.target.value)}>
              {symbols.map((s) => <option key={s}>{s}</option>)}
            </select>
          </label>
          <div className="text-right">
            <div className="text-base"><span className="text-down">{q?.b ?? "—"}</span> / <span className="text-buy">{q?.a ?? "—"}</span></div>
            <div className="text-muted">{spec.description}</div>
          </div>
        </div>

        <div role="tablist" className="flex border-b border-line">
          {(["market", "pending"] as const).map((t) => (
            <button key={t} role="tab" aria-selected={tab === t} className={`tab ${tab === t ? "tab-on" : ""}`} onClick={() => setTab(t)}>
              {t === "market" ? "Market Execution" : "Pending Order"}
            </button>
          ))}
        </div>

        {pending && (
          <div className="grid grid-cols-2 gap-2">
            <label><span className="mb-1 block text-muted">Type</span>
              <select className="field" value={type} onChange={(e) => setType(e.target.value as OrderType)}>
                {PENDING.map((t) => <option key={t} value={t}>{t.replace("_", " ")}</option>)}
              </select>
            </label>
            {/* the client's own limit/stop price: nothing shown here follows the market */}
            <Stepper label="Price" value={price} onChange={setPrice} placeholder="Enter price"
              onStep={(d) => setPrice(stepPrice(price, d, seed, spec.digits))} />
          </div>
        )}

        <div className="grid grid-cols-2 gap-2">
          <Stepper label={`Volume (lots ${spec.volume_min}–${spec.volume_max})`} value={lots} onChange={setLots}
            onStep={(d) => setLots(stepVolume(lots, d, spec))} />
          {pending ? (
            <label><span className="mb-1 block text-muted">Expiry</span>
              <select className="field" value={tif} onChange={(e) => setTif(e.target.value as "GTC" | "DAY")}>
                <option value="GTC">Good till cancelled</option>
                <option value="DAY">Today (UTC)</option>
              </select>
            </label>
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

        <div className="rounded border border-line bg-bg p-2" aria-label="Estimated margin">
          {pending ? margin(buy, "Required margin") : <>{margin(buy, "Margin to buy")}{margin(sell, "Margin to sell")}</>}
          <div className="flex justify-between"><span className="text-muted">Free margin</span><span>{money(state?.free_margin)}</span></div>
        </div>

        {!live && <p className="text-warn">No live price ({q?.st ?? "no quote"}): trading is paused for this symbol.</p>}

        {pending ? (
          <button className="btn-primary w-full py-2" disabled={!canSend} onClick={() => submit(type)}>Place {type.replace("_", " ")}</button>
        ) : (
          <div className="grid grid-cols-2 gap-2">
            <button className="rounded bg-sell py-2 text-sm font-bold text-white disabled:opacity-40" disabled={!canSend} onClick={() => submit("SELL")}>
              SELL {q?.b}
            </button>
            <button className="rounded bg-buy py-2 text-sm font-bold text-white disabled:opacity-40" disabled={!canSend} onClick={() => submit("BUY")}>
              BUY {q?.a}
            </button>
          </div>
        )}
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
