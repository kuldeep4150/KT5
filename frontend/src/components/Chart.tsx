import {
  ColorType, createChart, CrosshairMode, LineStyle,
  type IChartApi, type IPriceLine, type ISeriesApi, type UTCTimestamp,
} from "lightweight-charts";
import { useEffect, useRef, useState } from "react";
import { api } from "../api/client";
import type { Bar, Timeframe } from "../api/types";
import { applyTick } from "../lib/bars";
import { macd, rsi, sma, type Series } from "../lib/indicators";
import { buildLines, dragResult, type ChartLine, type LineKind } from "../lib/lines";
import { roundPrice } from "../lib/num";
import { members } from "../lib/watch";
import { useWatch } from "../store/watch";
import { journal } from "../store/journal";
import { rightRoom, useChartView } from "../store/chartView";
import { useMarket } from "../store/market";
import { cssColor, useTheme } from "../store/theme";
import { useTrading } from "../store/trading";
import BarInfo, { useBarInfo } from "./BarInfo";
import OneClick from "./OneClick";

const TIMEFRAMES: Timeframe[] = ["M1", "M5", "M15", "M30", "H1", "H4", "D1", "W1", "MN"];
type Style = "candles" | "bars" | "line";

/** Built when a chart is created: the colours depend on the current theme. */
const chartTheme = () => ({
  layout: { background: { type: ColorType.Solid, color: cssColor("panel") }, textColor: cssColor("muted"), fontSize: 11 },
  grid: { vertLines: { color: cssColor("raised") }, horzLines: { color: cssColor("raised") } },
  rightPriceScale: { borderColor: cssColor("line"), minimumWidth: 76 },
  timeScale: { borderColor: cssColor("line"), timeVisible: true, secondsVisible: false },
  crosshair: { mode: CrosshairMode.Normal },
});
const LINE_STYLE: Record<LineKind, { color: string; lineStyle: LineStyle }> = {
  entry: { color: "#3B82F6", lineStyle: LineStyle.Dashed },
  sl: { color: "#DC3C3C", lineStyle: LineStyle.Solid },
  tp: { color: "#1F9D4C", lineStyle: LineStyle.Solid },
  pending: { color: "#C2850C", lineStyle: LineStyle.Dashed },
  psl: { color: "#DC3C3C", lineStyle: LineStyle.Dotted },
  ptp: { color: "#1F9D4C", lineStyle: LineStyle.Dotted },
};

const ts = (t: number) => t as UTCTimestamp;
const points = (bars: Bar[], v: Series) => bars.map((b, i) => (v[i] === null ? { time: ts(b.t) } : { time: ts(b.t), value: v[i]! }));
const mainPoint = (b: Bar, style: Style) =>
  style === "line" ? { time: ts(b.t), value: Number(b.c) }
    : { time: ts(b.t), open: Number(b.o), high: Number(b.h), low: Number(b.l), close: Number(b.c) };

/** Put the switches into effect. With auto scroll on, the view returns to the newest candle. */
function applyView(c: IChartApi) {
  const { autoScroll, shift } = useChartView.getState();
  const scale = c.timeScale();
  const room = rightRoom(shift, scale.width(), scale.options().barSpacing);
  scale.applyOptions({ rightOffset: room, shiftVisibleRangeOnNewBar: autoScroll });
  if (autoScroll) scale.scrollToPosition(room, false);
}

/** The buttons on the chart stay left of the price scale, which widens with longer prices. */
function reportPriceWidth(c: IChartApi, wrapper: HTMLElement | null | undefined) {
  const width = c.priceScale("right").width();
  if (wrapper && width > 0) wrapper.style.setProperty("--price-width", `${width}px`);
}

/** On each price: come back to the newest candle if the view has been moved away from it. */
function follow(c: IChartApi) {
  const scale = c.timeScale();
  const room = scale.options().rightOffset;
  if (useChartView.getState().autoScroll && Math.abs(scale.scrollPosition() - room) > 0.5) scale.scrollToPosition(room, false);
}

export default function Chart() {
  const { autoScroll, shift, panel, toggle } = useChartView();
  const symbol = useMarket((s) => s.selected);
  const digits = useMarket((s) => s.specs[s.selected]?.digits);
  const [tf, setTf] = useState<Timeframe>("M5");
  const [style, setStyle] = useState<Style>("candles");
  const [show, setShow] = useState({ ma: true, rsi: false, macd: false });
  const [status, setStatus] = useState("Loading…");
  const mode = useTheme((s) => s.mode);
  // the symbols of the open watchlist, to pick the chart from (and to drop one onto the chart)
  const all = useMarket((s) => s.symbols);
  const { main: mainList, lists, active } = useWatch();
  const choices = members(all, { main: mainList, lists }, active);
  if (symbol && !choices.includes(symbol)) choices.unshift(symbol);
  const [dropping, setDropping] = useState(false);

  const box = useRef<HTMLDivElement>(null);
  const rsiBox = useRef<HTMLDivElement>(null);
  const macdBox = useRef<HTMLDivElement>(null);
  const chart = useRef<IChartApi | null>(null);
  const main = useRef<ISeriesApi<"Candlestick"> | ISeriesApi<"Bar"> | ISeriesApi<"Line"> | null>(null);

  useEffect(() => {
    if (!box.current || digits === undefined || !symbol) return;
    const theme = chartTheme();
    const up = cssColor("up");
    const down = cssColor("down");
    const c = createChart(box.current, { ...theme, autoSize: true });
    chart.current = c;
    const priceFormat = { type: "price" as const, precision: digits, minMove: Number(`1e-${digits}`) };
    const series =
      style === "candles" ? c.addCandlestickSeries({ upColor: up, downColor: down, wickUpColor: up, wickDownColor: down, borderVisible: false, priceFormat })
      : style === "bars" ? c.addBarSeries({ upColor: up, downColor: down, priceFormat })
      : c.addLineSeries({ color: "#58A6FF", lineWidth: 2, priceFormat });
    main.current = series;
    const maSeries = show.ma ? c.addLineSeries({ color: "#D29922", lineWidth: 1, priceFormat, priceLineVisible: false, lastValueVisible: false }) : null;

    const subs: IChartApi[] = [];
    const sub = (el: HTMLDivElement | null) => {
      if (!el) return null;
      // the library's attribution logo stays on the main chart only
      const s = createChart(el, { ...theme, layout: { ...theme.layout, attributionLogo: false }, autoSize: true,
        timeScale: { ...theme.timeScale, visible: false } });
      subs.push(s);
      return s;
    };
    const rsiChart = show.rsi ? sub(rsiBox.current) : null;
    const rsiSeries = rsiChart?.addLineSeries({ color: "#BC8CFF", lineWidth: 1, priceLineVisible: false });
    rsiSeries?.createPriceLine({ price: 70, color: cssColor("line"), lineStyle: LineStyle.Dashed, lineWidth: 1, axisLabelVisible: false, title: "" });
    rsiSeries?.createPriceLine({ price: 30, color: cssColor("line"), lineStyle: LineStyle.Dashed, lineWidth: 1, axisLabelVisible: false, title: "" });
    const macdChart = show.macd ? sub(macdBox.current) : null;
    const macdFmt = { type: "price" as const, precision: digits + 1, minMove: Number(`1e-${digits + 1}`) };
    const hist = macdChart?.addHistogramSeries({ color: cssColor("muted"), priceFormat: macdFmt, priceLineVisible: false });
    const macdLine = macdChart?.addLineSeries({ color: "#58A6FF", lineWidth: 1, priceFormat: macdFmt, priceLineVisible: false });
    const sigLine = macdChart?.addLineSeries({ color: "#F85149", lineWidth: 1, priceFormat: macdFmt, priceLineVisible: false });

    // indicator panes follow the main chart's visible range
    c.timeScale().subscribeVisibleLogicalRangeChange((r) => {
      if (r) subs.forEach((s) => s.timeScale().setVisibleLogicalRange(r));
    });

    let bars: Bar[] = [];
    let ready = false;
    let alive = true;

    // the values line follows the mouse; away from the chart it shows the newest candle
    let pointed: number | null = null;
    const values = () => useBarInfo.getState().show(
      (pointed === null ? undefined : bars.find((b) => b.t === pointed)) ?? bars[bars.length - 1] ?? null);
    useBarInfo.getState().show(null); // nothing from the previous symbol while loading
    c.subscribeCrosshairMove((p) => {
      pointed = typeof p.time === "number" ? p.time : null;
      values();
    });

    const indicators = () => {
      const closes = bars.map((b) => Number(b.c));
      maSeries?.setData(points(bars, sma(closes, 20)));
      rsiSeries?.setData(points(bars, rsi(closes, 14)));
      if (macdChart) {
        const m = macd(closes);
        hist?.setData(points(bars, m.hist));
        macdLine?.setData(points(bars, m.macd));
        sigLine?.setData(points(bars, m.signal));
      }
      const r = c.timeScale().getVisibleLogicalRange();
      if (r) subs.forEach((s) => s.timeScale().setVisibleLogicalRange(r));
    };

    const load = () => {
      setStatus("Loading…");
      api.get<{ bars: Bar[] }>(`/api/v1/market/bars?symbol=${encodeURIComponent(symbol)}&tf=${tf}&limit=500`)
        .then((r) => {
          if (!alive) return;
          bars = r.bars;
          series.setData(bars.map((b) => mainPoint(b, style)) as never);
          indicators();
          values();
          applyView(c);
          requestAnimationFrame(() => alive && reportPriceWidth(c, box.current?.parentElement)); // after it is drawn
          if (!useChartView.getState().autoScroll) c.timeScale().scrollToRealTime(); // a new chart starts at the present
          ready = true;
          setStatus(bars.length ? "" : "No history yet");
        })
        .catch((e) => alive && setStatus(`History unavailable: ${e.message}`));
    };
    load();

    const unsubscribe = useMarket.subscribe((now, before) => {
      if (now.feed === "online" && before.feed !== "online") load(); // fill the gap after a reconnect
      const q = now.quotes[symbol];
      if (!ready || !q || q.st !== "OK" || q === before.quotes[symbol]) return;
      const next = applyTick(bars[bars.length - 1], q.b, q.t, tf);
      if (!next) return;
      if (bars.length && bars[bars.length - 1].t === next.t) bars[bars.length - 1] = next;
      else bars.push(next);
      series.update(mainPoint(next, style) as never);
      indicators();
      values();
      follow(c);
      reportPriceWidth(c, box.current?.parentElement);
      setStatus("");
    });

    return () => {
      alive = false;
      unsubscribe();
      main.current = null;
      chart.current = null;
      subs.forEach((s) => s.remove());
      c.remove();
    };
  }, [symbol, tf, style, show, digits, mode]);

  // flipping a switch moves the chart already on screen
  useEffect(() => {
    const c = chart.current;
    if (!c) return;
    applyView(c);
    // switching the shift must show at once, also with auto scroll off
    if (!useChartView.getState().autoScroll) c.timeScale().scrollToPosition(c.timeScale().options().rightOffset, false);
  }, [shift]);
  useEffect(() => { if (chart.current) applyView(chart.current); }, [autoScroll]);

  useTradeLines(box, chart, main, symbol, digits, `${symbol}|${tf}|${style}|${show.ma}|${show.rsi}|${show.macd}|${digits}|${mode}`);

  return (
    <div className="flex h-full flex-col bg-bg">
      <div className="flex shrink-0 flex-wrap items-center gap-1 border-b border-line bg-panel px-2 py-1">
        <select className="field mr-1 w-auto py-0.5 font-bold" aria-label="Chart symbol" value={symbol ?? ""}
          onChange={(e) => useMarket.getState().select(e.target.value)}>
          {choices.map((s) => <option key={s} value={s}>{s}</option>)}
        </select>
        {TIMEFRAMES.map((t) => (
          <button key={t} aria-pressed={tf === t} className={`rounded px-1.5 py-0.5 ${tf === t ? "bg-accent text-white" : "text-muted hover:text-ink"}`} onClick={() => setTf(t)}>{t}</button>
        ))}
        <select className="field ml-2 w-auto py-0.5" aria-label="Chart type" value={style} onChange={(e) => setStyle(e.target.value as Style)}>
          <option value="candles">Candles</option><option value="bars">Bars</option><option value="line">Line</option>
        </select>
        {(["ma", "rsi", "macd"] as const).map((k) => (
          <label key={k} className="ml-2 flex items-center gap-1 text-muted">
            <input type="checkbox" checked={show[k]} onChange={() => setShow({ ...show, [k]: !show[k] })} />
            {k === "ma" ? "MA 20" : k === "rsi" ? "RSI 14" : "MACD"}
          </label>
        ))}
        <span className="ml-2 flex gap-1" role="group" aria-label="Chart scrolling">
          <ScrollButton label="Auto Scroll" hint="keep the newest candle in view" on={autoScroll} onClick={() => toggle("autoScroll")}>
            {/* arrow running into the right edge */}
            <path d="M14.5 2v12M7 8h6M10.5 5.5 13 8l-2.5 2.5" />
          </ScrollButton>
          <ScrollButton label="Chart Shift" hint="leave room to the right of the newest candle" on={shift} onClick={() => toggle("shift")}>
            {/* arrow pulling the candles away from the right edge */}
            <path d="M8.5 2v12M15 8H10M12.5 5.5 10 8l2.5 2.5" />
          </ScrollButton>
        </span>
        <button type="button" aria-pressed={panel} title="Show or hide the SELL / BUY buttons on the chart" onClick={() => toggle("panel")}
          className={`ml-1 rounded border px-1.5 py-0.5 ${panel ? "border-accent bg-accent/15 text-ink" : "border-line text-muted hover:text-ink"}`}>
          1-Click
        </button>
        <span className="ml-auto text-muted">{status || "Bid · UTC"}</span>
      </div>
      {/* the buttons sit beside the chart element, so a click on them never reaches the chart */}
      <div className={`relative flex min-h-0 flex-1 flex-col ${dropping ? "ring-2 ring-inset ring-accent" : ""}`}
        onDragOver={(e) => { e.preventDefault(); e.dataTransfer.dropEffect = "copy"; setDropping(true); }}
        onDragLeave={() => setDropping(false)}
        onDrop={(e) => {
          e.preventDefault(); setDropping(false);
          const dropped = e.dataTransfer.getData("text/plain");
          if (all.includes(dropped)) useMarket.getState().select(dropped); // a symbol dragged from the watchlist
        }}>
        <div ref={box} className="min-h-0 flex-1" data-testid="chart" />
        <OneClick />
      </div>
      {show.rsi && <div className="relative h-20 shrink-0 border-t border-line"><span className="absolute left-1 top-0 z-10 text-muted">RSI 14</span><div ref={rsiBox} className="h-full" /></div>}
      {show.macd && <div className="relative h-20 shrink-0 border-t border-line"><span className="absolute left-1 top-0 z-10 text-muted">MACD 12 26 9</span><div ref={macdBox} className="h-full" /></div>}
      <BarInfo />
    </div>
  );
}

function ScrollButton({ label, hint, on, onClick, children }: {
  label: string; hint: string; on: boolean; onClick(): void; children: React.ReactNode;
}) {
  return (
    <button type="button" aria-label={label} aria-pressed={on} title={`${label}: ${hint}`} onClick={onClick}
      className={`rounded border px-1 py-0.5 ${on ? "border-accent bg-accent/15 text-ink" : "border-line text-muted hover:text-ink"}`}>
      <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" aria-hidden="true">
        {/* two small candles */}
        <path d="M2 4v8M5 3v8" /><path d="M1 6h2v4H1zM4 5h2v4H4z" fill="currentColor" stroke="none" />
        {children}
      </svg>
    </button>
  );
}

/** Position / order / SL / TP price lines, draggable with the mouse. */
function useTradeLines(
  box: React.RefObject<HTMLDivElement>,
  chart: React.RefObject<IChartApi | null>,
  main: React.RefObject<ISeriesApi<"Candlestick"> | ISeriesApi<"Bar"> | ISeriesApi<"Line"> | null>,
  symbol: string,
  digits: number | undefined,
  chartKey: string,
) {
  const positions = useTrading((s) => s.positions);
  const orders = useTrading((s) => s.orders);
  const lines = buildLines(symbol, positions, orders);
  const signature = JSON.stringify(lines);
  const drawn = useRef<{ line: ChartLine; handle: IPriceLine }[]>([]);
  const dragging = useRef(false);
  const [redraw, setRedraw] = useState(0);

  useEffect(() => {
    const series = main.current;
    if (!series || dragging.current) return; // never move a line under the user's cursor
    drawn.current = (JSON.parse(signature) as ChartLine[]).map((line) => ({
      line,
      handle: series.createPriceLine({ price: Number(line.price), title: line.title, lineWidth: 1, axisLabelVisible: true, ...LINE_STYLE[line.kind] }),
    }));
    return () => {
      // the series may already be gone (symbol/timeframe changed): then there is nothing to remove
      if (main.current === series) drawn.current.forEach((d) => series.removePriceLine(d.handle));
      drawn.current = [];
    };
  }, [signature, chartKey, redraw, main]);

  useEffect(() => {
    const el = box.current;
    if (!el || digits === undefined) return;
    const yOf = (e: MouseEvent) => e.clientY - el.getBoundingClientRect().top;
    const hit = (y: number) => {
      const series = main.current;
      if (!series) return undefined;
      return drawn.current
        .map((d) => ({ d, gap: Math.abs((series.priceToCoordinate(Number(d.line.price)) ?? Infinity) - y) }))
        .filter((x) => x.gap <= 5)
        // exact levels win over the entry line, so an SL sitting on the entry can still be grabbed
        .sort((a, b) => a.gap - b.gap || Number(a.d.line.kind === "entry") - Number(b.d.line.kind === "entry"))[0]?.d;
    };
    const hover = (e: MouseEvent) => {
      if (!dragging.current) el.style.cursor = hit(yOf(e)) ? "ns-resize" : "";
    };
    let cancel: (() => void) | null = null;

    const down = (e: MouseEvent) => {
      const series = main.current;
      const target = hit(yOf(e));
      if (e.button !== 0 || !series || !target) return;
      e.preventDefault();
      e.stopPropagation(); // keep the chart from panning
      dragging.current = true;
      chart.current?.applyOptions({ handleScroll: false, handleScale: false });
      const preview = series.createPriceLine({ price: Number(target.line.price), title: target.line.title, color: cssColor("ink"), lineWidth: 1, lineStyle: LineStyle.Dashed, axisLabelVisible: true });
      let price: string | null = null;
      const startY = yOf(e);
      const move = (ev: MouseEvent) => {
        const raw = series.coordinateToPrice(yOf(ev));
        if (raw === null || raw <= 0 || Math.abs(yOf(ev) - startY) < 3) {
          // back at the starting point: releasing here changes nothing
          price = null;
          preview.applyOptions({ price: Number(target.line.price), title: target.line.title });
          return;
        }
        price = roundPrice(raw, digits);
        const t = useTrading.getState();
        const result = dragResult(target.line, price, t.positions, t.orders);
        const label = result?.type === "position" ? `${result.label} #${result.ticket}` : target.line.title;
        preview.applyOptions({ price: Number(price), title: `${label} → ${price}` });
      };
      const finish = (commit: boolean) => {
        window.removeEventListener("mousemove", move);
        window.removeEventListener("mouseup", up);
        window.removeEventListener("keydown", key);
        cancel = null;
        if (main.current === series) series.removePriceLine(preview);
        chart.current?.applyOptions({ handleScroll: true, handleScale: true });
        dragging.current = false;
        setRedraw((n) => n + 1);
        if (!commit || price === null) return;
        const t = useTrading.getState();
        const r = dragResult(target.line, price, t.positions, t.orders);
        if (!r) return journal("warn", "Chart", "the position or order no longer exists");
        if (r.type === "position") void t.modifyPosition(r.ticket, r.sl, r.tp);
        else void t.modifyOrder(r.ticket, r.price, r.sl, r.tp);
      };
      const up = () => finish(true);
      const key = (ev: KeyboardEvent) => ev.key === "Escape" && finish(false);
      cancel = () => finish(false);
      window.addEventListener("mousemove", move);
      window.addEventListener("mouseup", up);
      window.addEventListener("keydown", key);
    };

    el.addEventListener("mousedown", down, true);
    el.addEventListener("mousemove", hover);
    return () => {
      cancel?.();
      el.removeEventListener("mousedown", down, true);
      el.removeEventListener("mousemove", hover);
    };
  }, [box, chart, main, digits, chartKey]);
}
