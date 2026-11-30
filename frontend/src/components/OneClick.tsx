import { useEffect, useState } from "react";
import { exactVolume, splitPrice, stepVolume } from "../lib/num";
import { useChartView } from "../store/chartView";
import { useJournal } from "../store/journal";
import { useMarket, type Dir } from "../store/market";
import { useTrading } from "../store/trading";
import { useUi } from "../store/ui";

const RESULT_MS = 6000;

/* MT5's shading, light at the top to deep at the bottom, across the labels and then the prices. */
const SHADES = {
  red: { label: "bg-[linear-gradient(#FB4C4C,#DF3030)]", price: "bg-[linear-gradient(#D92A2A,#B20303)]" },
  blue: { label: "bg-[linear-gradient(#4C8CFB,#3070DF)]", price: "bg-[linear-gradient(#2A69D9,#0344B2)]" },
};
/** As in MT5: a side is red while its price is falling and blue while it is rising. */
const paint = (dir: Dir | undefined, side: "BUY" | "SELL") => SHADES[(dir ? dir < 0 : side === "SELL") ? "red" : "blue"];

/** The small leading digits, the large pair, and the raised last digit. */
function BigPrice({ price, digits }: { price: string | undefined; digits: number }) {
  if (!price) return <span className="text-sm">—</span>;
  const [lead, pips, frac] = splitPrice(price, digits);
  return (
    <span className="whitespace-nowrap">
      <span className="text-[10px] font-bold">{lead.replace(/\.$/, "")}</span>{" "}
      <span className="text-[20px] font-normal leading-none">{pips}</span>
      {frac && <sup className="text-[10px] font-bold">{frac}</sup>}
    </span>
  );
}

/** One-click trading in the chart's top right corner, laid out as in MT5: SELL, volume, BUY above
 *  the two prices. A press sends a market order at once, for the symbol the chart shows. */
export default function OneClick() {
  const symbol = useMarket((s) => s.selected);
  const q = useMarket((s) => s.quotes[s.selected]);
  const open = useChartView((s) => s.panel);
  const spec = useMarket((s) => s.specs[symbol]);
  const { lots, setLots } = useUi();
  const place = useTrading((s) => s.place);
  const busy = useTrading((s) => s.busy.order);
  const login = useTrading((s) => s.login);
  const [sentAt, setSentAt] = useState<number | null>(null);
  if (!spec || !open) return null;
  // exactly as typed: a typo is never "corrected" into a different position size
  const volume = exactVolume(lots, spec);
  const tradable = q?.st === "OK" && login !== null && !busy && volume !== null;

  const go = (type: "BUY" | "SELL") => {
    if (volume === null) return;
    setSentAt(Date.now());
    // send the price the trader saw, so the server enforces the allowed deviation
    void place({ symbol, type, volume, price: type === "BUY" ? q!.a : q!.b });
  };

  const label = (side: "BUY" | "SELL", dir: Dir | undefined) => (
    <button type="button" className={`text-[11px] text-white hover:brightness-110 disabled:opacity-40 ${paint(dir, side).label}`} disabled={!tradable}
      onClick={() => go(side)}>{side}</button>
  );
  const price = (side: "BUY" | "SELL", dir: Dir | undefined, value: string | undefined) => (
    <button type="button" className={`flex h-9 items-center justify-center overflow-hidden text-white hover:brightness-110 disabled:opacity-40 ${paint(dir, side).price}`}
      aria-label={`${side} at ${value ?? "no price"}`} disabled={!tradable} onClick={() => go(side)}>
      <BigPrice price={value} digits={spec.digits} />
    </button>
  );
  const arrow = "w-4 text-[8px] text-black hover:bg-black/10"; // the volume box is white in both themes, as in MT5

  return (
    // inside the candle area: to the left of the price scale, whose width the chart reports
    <div className="absolute right-[calc(var(--price-width,76px)+4px)] top-1 z-10 w-44" aria-label="One-click trading">
      <div className="overflow-hidden rounded-sm border border-black/40 bg-black/40 shadow-lg">
        <div className="grid h-[22px] grid-cols-[2.75rem_1fr_2.75rem] gap-px">
          {label("SELL", q?.bidDir)}
          <span className="flex min-w-0 bg-white">
            <button type="button" className={arrow} aria-label="Decrease Lots" onClick={() => setLots(stepVolume(lots, -1, spec))}>▼</button>
            <input className={`min-w-0 flex-1 bg-white pr-0.5 text-right text-[11px] outline-none ${volume === null ? "text-sell" : "text-black"}`}
              inputMode="decimal" aria-label="Lots" value={lots} onChange={(e) => setLots(e.target.value.replace(",", "."))} />
            <button type="button" className={arrow} aria-label="Increase Lots" onClick={() => setLots(stepVolume(lots, 1, spec))}>▲</button>
          </span>
          {label("BUY", q?.askDir)}
        </div>
        <div className="mt-px grid grid-cols-2 gap-px">
          {price("SELL", q?.bidDir, q?.b)}
          {price("BUY", q?.askDir, q?.a)}
        </div>
      </div>
      {volume === null && <p className="mt-1 rounded bg-panel px-1 text-[11px] text-down">Lots must be {spec.volume_min}–{spec.volume_max} in steps of {spec.volume_step}.</p>}
      {sentAt !== null && <Result key={sentAt} since={sentAt} />}
    </div>
  );
}

/** What became of the last press: with no confirmation window, this is where it is said. */
function Result({ since }: { since: number }) {
  const last = useJournal((s) => s.entries.find((e) => e.source === "Trade" && e.level !== "info" && e.time >= since));
  const [gone, setGone] = useState(false);
  useEffect(() => {
    if (!last) return;
    const t = setTimeout(() => setGone(true), RESULT_MS);
    return () => clearTimeout(t);
  }, [last]);
  if (gone) return null;
  const tone = !last ? "text-muted" : last.level === "error" ? "text-down" : last.level === "warn" ? "text-warn" : "text-up";
  return <p role="status" className={`mt-1 rounded border border-line bg-panel px-1 text-[11px] ${tone}`}>{last?.message ?? "Sending…"}</p>;
}
