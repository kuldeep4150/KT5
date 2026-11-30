import { exactVolume, splitPrice, stepVolume } from "../lib/num";
import { useChartView } from "../store/chartView";
import { useMarket } from "../store/market";
import { useTrading } from "../store/trading";
import { useUi } from "../store/ui";
import { Modal, Stepper } from "./ui";

function BigPrice({ price, digits }: { price: string | undefined; digits: number }) {
  if (!price) return <span className="text-lg">—</span>;
  const [lead, pips, frac] = splitPrice(price, digits);
  return <span>{lead}<span className="text-xl font-bold">{pips}</span><sup>{frac}</sup></span>;
}

/** SELL and BUY on the chart, for the symbol it shows. Can be folded away. */
export default function OneClick() {
  const symbol = useMarket((s) => s.selected);
  const q = useMarket((s) => s.quotes[s.selected]);
  const open = useChartView((s) => s.panel);
  const toggle = useChartView((s) => s.toggle);
  const spec = useMarket((s) => s.specs[symbol]);
  const { oneClick, askOneClick, lots, setLots, setOneClick, setAskOneClick, openOrder } = useUi();
  const place = useTrading((s) => s.place);
  const busy = useTrading((s) => s.busy.order);
  const login = useTrading((s) => s.login);
  if (!spec) return null;
  if (!open) {
    return (
      <button type="button" className="btn absolute right-[84px] top-1 z-10 shadow" aria-label="Show the trade buttons"
        onClick={() => toggle("panel")}>Sell / Buy ▾</button>
    );
  }
  const volume = exactVolume(lots, spec);
  const tradable = q?.st === "OK" && login !== null && !busy && (!oneClick || volume !== null);

  const go = (type: "BUY" | "SELL") => {
    if (!oneClick) return openOrder(symbol);
    // send the price the trader saw, so the server enforces the allowed deviation
    if (volume === null) return;
    void place({ symbol, type, volume, price: type === "BUY" ? q!.a : q!.b });
  };

  return (
    <div className="absolute right-[84px] top-1 z-10 w-56 rounded-lg border border-line bg-panel/95 p-2 shadow-lg" aria-label="One-click trading">
      <div className="mb-1 flex items-center justify-between gap-2">
        <b>{symbol}</b>
        <label className="ml-auto flex items-center gap-1 text-muted">
          <input type="checkbox" checked={oneClick}
            onChange={(e) => (e.target.checked ? setAskOneClick(true) : setOneClick(false))} />
          One-click
        </label>
        <button type="button" className="px-1 text-muted hover:text-ink" aria-label="Hide the trade buttons" title="Hide"
          onClick={() => toggle("panel")}>✕</button>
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
