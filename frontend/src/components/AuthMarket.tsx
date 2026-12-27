/* The market side of the sign-in page. Every figure comes from the live price feed: nothing is
 * invented, and a part with no data is simply left out. */
import { useEffect, useState } from "react";
import { api } from "../api/client";
import type { Bar, Quote } from "../api/types";
import { candlePlot } from "../lib/candles";
import { dayChange } from "../lib/watch";
import { useWatch } from "../store/watch";
import { Icon, type IconName } from "./Icon";

const FEATURED: [string, string][] = [["XAUUSD", "Gold"], ["EURUSD", "EUR / USD"], ["BTCUST", "Bitcoin"]];
const W = 560, H = 210;

/** Run `load` now and then every `ms`, one at a time, until the page is left. */
function useRepeat(load: () => Promise<void>, ms: number, key: string) {
  useEffect(() => {
    let alive = true;
    let timer: ReturnType<typeof setTimeout>;
    const run = () => void load().catch(() => undefined).finally(() => { if (alive) timer = setTimeout(run, ms); });
    run();
    return () => { alive = false; clearTimeout(timer); };
  }, [ms, key]); // eslint-disable-line react-hooks/exhaustive-deps -- `key` says when `load` really changes
}

export function useQuotes() {
  const [quotes, setQuotes] = useState<Quote[]>([]);
  useRepeat(async () => setQuotes((await api.get<{ q: Quote[] }>("/api/v1/market/quotes")).q), 3000, "quotes");
  const names = quotes.map((q) => q.s).join(",");
  const loadCloses = useWatch((s) => s.loadCloses);
  useEffect(() => { if (names) void loadCloses(names.split(",")); }, [names, loadCloses]);
  return quotes;
}

function Change({ quote }: { quote: Quote }) {
  const close = useWatch((s) => s.closes[quote.s]);
  const digits = quote.b.split(".")[1]?.length ?? 0;
  const c = dayChange(quote.b, close, digits);
  if (!c) return null;
  return <span className={c.dir > 0 ? "text-up" : c.dir < 0 ? "text-down" : "text-muted"}>{c.dir > 0 ? "▲" : c.dir < 0 ? "▼" : ""} {c.percent}</span>;
}

export function AuthTicker({ quotes }: { quotes: Quote[] }) {
  if (!quotes.length) return <div className="h-9 shrink-0" />;
  return (
    <div className="h-9 shrink-0 overflow-hidden border-b border-line bg-black/25 text-[13px]" aria-label="Live prices">
      <div className="ticker h-full">
        {[0, 1].map((half) => (
          <div key={half} className="flex" aria-hidden={half === 1}>
            {quotes.map((q) => (
              <span key={q.s} className="flex items-center gap-2 whitespace-nowrap border-r border-line px-5">
                <b>{q.s}</b><span>{q.b}</span><Change quote={q} />
              </span>
            ))}
          </div>
        ))}
      </div>
    </div>
  );
}

export function AuthChart({ quotes }: { quotes: Quote[] }) {
  const shown = FEATURED.filter(([s]) => quotes.some((q) => q.s === s));
  const [picked, setPicked] = useState("XAUUSD");
  const symbol = shown.some(([s]) => s === picked) ? picked : shown[0]?.[0] ?? "";
  const [data, setData] = useState<{ symbol: string; bars: Bar[] }>({ symbol: "", bars: [] });
  useRepeat(async () => {
    if (!symbol) return;
    const r = await api.get<{ bars: Bar[] }>(`/api/v1/market/bars?symbol=${symbol}&tf=M15&limit=48`);
    setData({ symbol, bars: r.bars });
  }, 15_000, symbol);

  const quote = quotes.find((q) => q.s === symbol);
  if (!quote) return null;
  const plot = data.symbol === symbol ? candlePlot(data.bars, W, H, Number(quote.b)) : null;
  const liveY = plot?.y(Number(quote.b)) ?? 0;

  return (
    <div className="glass rounded-2xl p-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="text-[12px] text-muted">{shown.find(([s]) => s === symbol)?.[1]} · {symbol} · 15 min</div>
          <div className="flex items-baseline gap-3">
            <span className="text-3xl font-bold" data-testid="auth-price">{quote.b}</span>
            <span className="text-sm font-semibold"><Change quote={quote} /></span>
          </div>
        </div>
        <div role="group" aria-label="Chart symbol" className="flex gap-1 rounded-lg bg-black/25 p-1">
          {shown.map(([s, name]) => (
            <button key={s} type="button" aria-pressed={s === symbol} onClick={() => setPicked(s)}
              className={`rounded-md px-3 py-1.5 font-semibold ${s === symbol ? "bg-accent text-white" : "text-muted hover:text-ink"}`}>{name}</button>
          ))}
        </div>
      </div>
      <svg viewBox={`0 0 ${W} ${H}`} className="mt-3 block h-auto w-full" role="img" aria-label={`${symbol} price chart`}>
        <defs>
          <linearGradient id="auth-area" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0" stopColor="#38bdf8" stopOpacity="0.28" /><stop offset="1" stopColor="#38bdf8" stopOpacity="0" />
          </linearGradient>
        </defs>
        {[0.2, 0.4, 0.6, 0.8].map((f) => <line key={f} x1="0" x2={W} y1={H * f} y2={H * f} className="stroke-line" strokeDasharray="2 6" />)}
        {plot && (
          <>
            <path d={`${plot.line}L${plot.candles[plot.candles.length - 1].x} ${H}L${plot.candles[0].x} ${H}Z`} fill="url(#auth-area)" />
            {plot.candles.map((k, i) => (
              <g key={i} className={k.up ? "fill-up stroke-up" : "fill-down stroke-down"}>
                <line x1={k.x} x2={k.x} y1={k.wickTop} y2={k.wickBottom} strokeWidth="1.2" />
                <rect x={k.x - plot.step * 0.32} width={plot.step * 0.64} y={k.bodyTop} height={k.bodyHeight} rx="1" stroke="none" />
              </g>
            ))}
            <line x1="0" x2={W} y1={liveY} y2={liveY} stroke="#38bdf8" strokeDasharray="5 5" />
            <circle cx={W - 4} cy={liveY} r="4" fill="#38bdf8" className="animate-pulse" />
          </>
        )}
      </svg>
    </div>
  );
}

const FEATURES: [IconName, string, string][] = [
  ["bolt", "One-click trading", "Buy and sell straight from the chart"],
  ["wallet", "USDT funding", "TRC20 and BEP20 deposits"],
  ["chart", "Standard account", "One account for forex and the Indian market"],
  ["bell", "Price alerts", "Be told when your price is reached"],
];

export function AuthFeatures() {
  return (
    <ul className="grid gap-3 sm:grid-cols-2">
      {FEATURES.map(([icon, title, text]) => (
        <li key={title} className="glass flex items-center gap-3 rounded-xl p-3">
          <span className="brand-gradient flex h-10 w-10 shrink-0 items-center justify-center rounded-lg text-white"><Icon name={icon} size={20} /></span>
          <span><b className="block text-[13px]">{title}</b><span className="text-[12px] text-muted">{text}</span></span>
        </li>
      ))}
    </ul>
  );
}
