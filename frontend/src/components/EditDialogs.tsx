import { useEffect, useState } from "react";
import type { Order, Position, Spec } from "../api/types";
import { D, isNum, pips, signClass, stepVolume } from "../lib/num";
import { useCash } from "../store/currency";
import { useMarket } from "../store/market";
import { useTrading } from "../store/trading";
import { useTradeError } from "../store/tradeError";
import { useUi } from "../store/ui";
import { Modal, Stepper, stepPrice } from "./ui";

const ok = (v: string) => v === "" || (isNum(v) && D(v).gt(0));

export function ModifyPositionDialog() {
  const ticket = useUi((s) => s.editTicket);
  const position = useTrading((s) => s.positions.find((p) => p.ticket === ticket));
  const spec = useMarket((s) => (position ? s.specs[position.symbol] : undefined));
  if (!position || !spec) return null;
  return <PositionForm key={position.ticket} p={position} spec={spec} />;
}

function PositionForm({ p, spec }: { p: Position; spec: Spec }) {
  const close = useUi((s) => s.editPosition);
  const { modifyPosition, close: closePosition, busy } = useTrading();
  const live = useMarket((s) => s.quotes[p.symbol]);
  const cash = useCash();
  const [sl, setSl] = useState(p.sl ?? "");
  const [tp, setTp] = useState(p.tp ?? "");
  const [volume, setVolume] = useState(p.volume);
  const working = busy[`pos:${p.ticket}`];
  // the admin's minimum holding time, counted down here so the client always sees why a close is refused
  const hold = useTrading((s) => s.state?.min_close_seconds) ?? 0;
  const refused = useTradeError((s) => s.text);
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => { const t = setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(t); }, []);
  const wait = hold > 0 ? Math.ceil((new Date(p.opened_at).getTime() + hold * 1000 - now) / 1000) : 0;
  const ref = (p.side === "BUY" ? live?.b : live?.a) ?? p.price_open;
  const volumeOk = isNum(volume) && D(volume).gt(0) && D(volume).lte(p.volume) &&
    D(volume).eq(D(stepVolume(volume, 0, spec))) &&
    (D(volume).eq(p.volume) || D(p.volume).minus(volume).gte(spec.volume_min));

  return (
    <Modal title={`Position #${p.ticket} — ${p.side} ${p.volume} ${p.symbol}`} onClose={() => close(null)}>
      <div className="space-y-3">
        <div className="flex justify-between">
          <span>Open <b>{p.price_open}</b> → now <b>{ref}</b></span>
          <b className={signClass(p.profit)}>{cash.text(p.profit)}</b>
        </div>
        <div className="grid grid-cols-2 gap-2">
          {([["Stop Loss", sl, setSl], ["Take Profit", tp, setTp]] as const).map(([label, v, setV]) => (
            <div key={label}>
              <Stepper label={label} value={v} onChange={setV} placeholder="none" onStep={(d) => setV(stepPrice(v, d, ref, spec.digits))} />
              <p className="mt-1 text-[11px] text-muted">{isNum(v) ? `${pips(ref, v, spec.digits)} pips from market` : "pips: —"}</p>
            </div>
          ))}
        </div>
        <button className="btn-primary w-full" disabled={working || !ok(sl) || !ok(tp)}
          onClick={async () => { if (await modifyPosition(p.ticket, sl || null, tp || null)) close(null); }}>
          Modify SL / TP
        </button>
        <hr className="border-line" />
        <Stepper label="Volume to close" value={volume} onChange={setVolume} onStep={(d) => setVolume(stepVolume(volume, d, { ...spec, volume_max: p.volume }))} />
        {hold > 0 && (
          <p className={`rounded border p-2 ${wait > 0 ? "border-amber-500 text-amber-400" : "border-line text-muted"}`} role="status">
            Minimum holding time: <b>{hold} seconds</b>. {wait > 0 ? `You can't exit this trade for another ${wait} seconds (${Math.floor(wait / 60)}:${String(wait % 60).padStart(2, "0")}).` : "You can close this trade now."}
          </p>
        )}
        {refused && <p className="rounded border border-red-500 p-2 text-red-500" role="alert">{refused}</p>}
        <button className="w-full rounded bg-sell py-1.5 font-semibold text-white disabled:opacity-40" disabled={working || !volumeOk || live?.st !== "OK"}
          onClick={async () => { if (await closePosition(p, volume)) close(null); }}>
          {volumeOk && D(volume).lt(p.volume) ? `Partially close ${volume} lots` : "Close position"} at market
        </button>
      </div>
    </Modal>
  );
}

export function ModifyOrderDialog() {
  const ticket = useUi((s) => s.editOrder);
  const order = useTrading((s) => s.orders.find((o) => o.ticket === ticket));
  const spec = useMarket((s) => (order ? s.specs[order.symbol] : undefined));
  if (!order || !spec) return null;
  return <PendingForm key={order.ticket} o={order} spec={spec} />;
}

function PendingForm({ o, spec }: { o: Order; spec: Spec }) {
  const close = useUi((s) => s.editPending);
  const { modifyOrder, cancelOrder, busy } = useTrading();
  const [price, setPrice] = useState(o.price_trigger ?? "");
  const [sl, setSl] = useState(o.sl ?? "");
  const [tp, setTp] = useState(o.tp ?? "");
  const working = busy[`ord:${o.ticket}`];
  const seed = o.price_trigger ?? "0";
  return (
    <Modal title={`Order #${o.ticket} — ${o.type.replace("_", " ")} ${o.volume_initial} ${o.symbol}`} onClose={() => close(null)}>
      <div className="space-y-3">
        <Stepper label="Price" value={price} onChange={setPrice} onStep={(d) => setPrice(stepPrice(price, d, seed, spec.digits))} />
        <div className="grid grid-cols-2 gap-2">
          <Stepper label="Stop Loss" value={sl} onChange={setSl} placeholder="none" onStep={(d) => setSl(stepPrice(sl, d, price || seed, spec.digits))} />
          <Stepper label="Take Profit" value={tp} onChange={setTp} placeholder="none" onStep={(d) => setTp(stepPrice(tp, d, price || seed, spec.digits))} />
        </div>
        <div className="grid grid-cols-2 gap-2">
          <button className="btn" disabled={working} onClick={async () => { if (await cancelOrder(o.ticket)) close(null); }}>Cancel order</button>
          <button className="btn-primary" disabled={working || !isNum(price) || !ok(sl) || !ok(tp)}
            onClick={async () => { if (await modifyOrder(o.ticket, price, sl || null, tp || null)) close(null); }}>
            Modify order
          </button>
        </div>
      </div>
    </Modal>
  );
}
