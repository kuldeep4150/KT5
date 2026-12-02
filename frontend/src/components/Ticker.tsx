/* A moving strip of prices with the day's change. */
import { useEffect } from "react";
import { dayChange } from "../lib/watch";
import { useMarket } from "../store/market";
import { useUi } from "../store/ui";
import { useWatch } from "../store/watch";

const REFRESH_MS = 5 * 60_000;

export default function Ticker() {
  const symbols = useMarket((s) => s.symbols);
  const loadCloses = useWatch((s) => s.loadCloses);
  const list = symbols.join(",");

  // the previous close changes once a day: fetch it at the start, then now and again
  useEffect(() => {
    if (!list) return;
    const run = () => void loadCloses(list.split(","));
    run();
    const timer = setInterval(run, REFRESH_MS);
    return () => clearInterval(timer);
  }, [list, loadCloses]);

  // a steady speed however many symbols there are: about 3 seconds per symbol
  if (!symbols.length) return null;
  return (
    <div className="shrink-0 overflow-hidden border-b border-line bg-panel" aria-label="Price ticker">
      <div className="ticker" style={{ animationDuration: `${Math.max(40, symbols.length * 3)}s` }}>
        {[0, 1].map((half) => (
          // the second half is the seamless repeat: hidden from keyboards and screen readers
          <div key={half} className="flex" aria-hidden={half === 1}>
            {symbols.map((s) => <Item key={s} symbol={s} repeat={half === 1} />)}
          </div>
        ))}
      </div>
    </div>
  );
}

function Item({ symbol, repeat }: { symbol: string; repeat: boolean }) {
  const q = useMarket((s) => s.quotes[symbol]);
  const digits = useMarket((s) => s.specs[symbol]?.digits ?? 5);
  const ref = useWatch((s) => s.closes[symbol]);
  const change = dayChange(q?.b, ref, digits);
  const tone = !change || change.dir === 0 ? "text-muted" : change.dir > 0 ? "text-up" : "text-down";
  return (
    <button tabIndex={repeat ? -1 : 0} className="flex items-center gap-2 whitespace-nowrap border-r border-line px-4 py-1 hover:bg-raised"
      onClick={() => { useMarket.getState().select(symbol); useUi.getState().setPage("trade"); }}>
      <b>{symbol}</b>
      <span className={q?.st === "OK" ? "" : "text-muted"}>{q?.b ?? "—"}</span>
      <span className={tone}>{change ? `${change.dir > 0 ? "▲" : change.dir < 0 ? "▼" : ""} ${change.percent}` : "—"}</span>
    </button>
  );
}
