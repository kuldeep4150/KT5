import { exactVolume, splitPrice, stepVolume } from "../lib/num";
import { useMarket, type LiveQuote } from "../store/market";
import { useTrading } from "../store/trading";
import { useUi } from "../store/ui";
import { Modal, Stepper } from "./ui";

const flash = (d: number) => (d > 0 ? "flash-up" : d < 0 ? "flash-down" : "");
const tone = (d: number) => (d > 0 ? "text-up" : d < 0 ? "text-down" : "text-ink");

export default function MarketWatch() {
  const symbols = useMarket((s) => s.symbols);
  const quotes = useMarket((s) => s.quotes);
  const selected = useMarket((s) => s.selected);
  const select = useMarket((s) => s.select);
  const openOrder = useUi((s) => s.openOrder);

  return (
    <div className="flex h-full flex-col bg-panel">
      <div className="min-h-0 flex-1 overflow-auto">
        <table className="w-full border-collapse" aria-label="Market Watch">
          <thead>
            <tr>
              <th className="th">Symbol</th><th className="th">Bid</th><th className="th">Ask</th>
              <th className="th" title="Spread in points">Spr</th>
            </tr>
          </thead>
          <tbody>
            {symbols.map((s) => {
              const q = quotes[s];
              const live = q?.st === "OK";
              return (
                <tr key={s} onClick={() => select(s)} onDoubleClick={() => openOrder(s)} data-symbol={s}
                  title={q ? `High ${q.h ?? "—"}  Low ${q.l ?? "—"}` : "No price yet"}
                  className={`cursor-pointer border-b border-line/50 ${s === selected ? "bg-raised" : "hover:bg-raised/60"}`}>
                  <td className="td">
                    <b>{s}</b>
                    {q && !live && <span className="ml-1 rounded bg-warn/20 px-1 text-[10px] text-warn">{q.st}</span>}
                    <div className="text-[10px] text-muted">H {q?.h ?? "—"} L {q?.l ?? "—"}</div>
                  </td>
                  {/* the key restarts the flash animation on every change */}
                  <td key={`b${q?.b}`} className={`td ${live ? `${tone(q.bidDir)} ${flash(q.bidDir)}` : "text-muted"}`}>{q?.b ?? "—"}</td>
                  <td key={`a${q?.a}`} className={`td ${live ? `${tone(q.askDir)} ${flash(q.askDir)}` : "text-muted"}`}>{q?.a ?? "—"}</td>
                  <td className="td text-muted">{q?.sp ?? "—"}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <OneClick symbol={selected} q={quotes[selected]} />
    </div>
  );
}

function BigPrice({ price, digits }: { price: string | undefined; digits: number }) {
  if (!price) return <span className="text-lg">—</span>;
  const [lead, pips, frac] = splitPrice(price, digits);
  return <span>{lead}<span className="text-xl font-bold">{pips}</span><sup>{frac}</sup></span>;
}

function OneClick({ symbol, q }: { symbol: string; q: LiveQuote | undefined }) {
  const spec = useMarket((s) => s.specs[symbol]);
  const { oneClick, askOneClick, lots, setLots, setOneClick, setAskOneClick, openOrder } = useUi();
  const place = useTrading((s) => s.place);
  const busy = useTrading((s) => s.busy.order);
  const login = useTrading((s) => s.login);
  if (!spec) return null;
  const volume = exactVolume(lots, spec);
  const tradable = q?.st === "OK" && login !== null && !busy && (!oneClick || volume !== null);

  const go = (type: "BUY" | "SELL") => {
    if (!oneClick) return openOrder(symbol);
    // send the price the trader saw, so the server enforces the allowed deviation
    if (volume === null) return;
    void place({ symbol, type, volume, price: type === "BUY" ? q!.a : q!.b });
  };

  return (
    <div className="border-t border-line p-2" aria-label="One-click trading">
      <div className="mb-1 flex items-center justify-between">
        <b>{symbol}</b>
        <label className="flex items-center gap-1 text-muted">
          <input type="checkbox" checked={oneClick}
            onChange={(e) => (e.target.checked ? setAskOneClick(true) : setOneClick(false))} />
          One-click
        </label>
      </div>
      <Stepper label="Lots" value={lots} onChange={setLots} onStep={(d) => setLots(stepVolume(lots, d, spec))} />
      {volume === null && <p className="text-down">Lots must be {spec.volume_min}–{spec.volume_max} in steps of {spec.volume_step}.</p>}
      <div className="mt-1 grid grid-cols-2 gap-1">
        <button className="rounded bg-sell py-1 text-white disabled:opacity-40" disabled={!tradable} onClick={() => go("SELL")}>
          <div className="text-[10px]">SELL</div><BigPrice price={q?.b} digits={spec.digits} />
        </button>
        <button className="rounded bg-buy py-1 text-white disabled:opacity-40" disabled={!tradable} onClick={() => go("BUY")}>
          <div className="text-[10px]">BUY</div><BigPrice price={q?.a} digits={spec.digits} />
        </button>
      </div>
      {askOneClick && (
        <Modal title="Enable one-click trading" onClose={() => setAskOneClick(false)}>
          <p className="mb-3">
            With one-click trading, SELL and BUY send a market order <b>immediately</b>, and the ✕ on a position closes it
            <b> immediately</b>, without any confirmation. It stays on until you turn it off or reload the page.
          </p>
          <div className="flex justify-end gap-2">
            <button className="btn" onClick={() => setAskOneClick(false)}>Cancel</button>
            <button className="btn-primary" onClick={() => setOneClick(true)}>Enable</button>
          </div>
        </Modal>
      )}
    </div>
  );
}
