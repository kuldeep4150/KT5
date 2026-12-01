/* Two price tiles at the left of the top bar, and the small list for choosing them. */
import { useEffect, useRef, useState } from "react";
import { featuredSymbols } from "../lib/name";
import { dayChange } from "../lib/watch";
import { useMarket } from "../store/market";
import { useUi } from "../store/ui";
import { useWatch } from "../store/watch";
import { Icon } from "./Icon";

const KEY = "kt5.featured"; // kept in this browser only

function stored(): string[] {
  try {
    const v = JSON.parse(localStorage.getItem(KEY) ?? "[]");
    return Array.isArray(v) ? v.filter((s): s is string => typeof s === "string") : [];
  } catch {
    return [];
  }
}

export default function Featured() {
  const symbols = useMarket((s) => s.symbols);
  const [chosen, setChosen] = useState(stored);
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLSpanElement>(null);
  const shown = featuredSymbols(chosen, symbols);

  useEffect(() => {
    if (!open) return;
    const outside = (e: MouseEvent) => { if (!box.current?.contains(e.target as Node)) setOpen(false); };
    window.addEventListener("mousedown", outside);
    return () => window.removeEventListener("mousedown", outside);
  }, [open]);

  const pick = (place: number, symbol: string) => {
    const next = [...shown];
    next[place] = symbol;
    setChosen(next);
    try {
      localStorage.setItem(KEY, JSON.stringify(next));
    } catch {
      /* not remembered */
    }
  };

  if (!shown.length) return null;
  return (
    <span ref={box} className="relative hidden items-center gap-2 min-[1500px]:flex">
      {shown.map((s) => <Tile key={s} symbol={s} />)}
      <button className="rounded p-1 text-muted hover:text-ink" aria-label="Choose the featured symbols" aria-expanded={open}
        onClick={() => setOpen(!open)}><Icon name="down" /></button>
      {open && (
        <div className="absolute left-0 top-14 w-56 space-y-2 rounded-lg border border-line bg-panel p-3 shadow-2xl">
          {shown.map((s, i) => (
            <label key={i} className="block"><span className="mb-1 block text-muted">{i ? "Second" : "First"} symbol</span>
              <select className="field" value={s} onChange={(e) => pick(i, e.target.value)}>
                {symbols.filter((x) => x === s || !shown.includes(x)).map((x) => <option key={x}>{x}</option>)}
              </select>
            </label>
          ))}
        </div>
      )}
    </span>
  );
}

function Tile({ symbol }: { symbol: string }) {
  const q = useMarket((s) => s.quotes[symbol]);
  const digits = useMarket((s) => s.specs[symbol]?.digits ?? 5);
  const ref = useWatch((s) => s.closes[symbol]);
  const change = dayChange(q?.b, ref, digits);
  const tone = !change || change.dir === 0 ? "text-muted" : change.dir > 0 ? "text-up" : "text-down";
  return (
    <button className="w-40 rounded-md bg-white/5 px-2.5 py-1 text-left hover:bg-raised"
      onClick={() => { useMarket.getState().select(symbol); useUi.getState().setPage("trade"); }}>
      <span className="flex justify-between gap-2"><b>{symbol}</b><b className={tone}>{change?.diff ?? "—"}</b></span>
      <span className="flex justify-between gap-2"><span className={q?.st === "OK" ? "" : "text-muted"}>{q?.b ?? "—"}</span>
        <span className={`text-[11px] ${tone}`}>{change ? `(${change.percent})` : ""}</span></span>
    </button>
  );
}
