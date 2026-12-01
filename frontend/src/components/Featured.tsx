/* Two pinned symbols above the Market Watch search. Edit mode changes which two they are. */
import { useState } from "react";
import { featuredSymbols } from "../lib/name";
import { dayChange } from "../lib/watch";
import { useMarket } from "../store/market";
import { useUi } from "../store/ui";
import { useWatch } from "../store/watch";

const KEY = "kt5.featured"; // kept in this browser only

function stored(): string[] {
  try {
    const v = JSON.parse(localStorage.getItem(KEY) ?? "[]");
    return Array.isArray(v) ? v.filter((s): s is string => typeof s === "string") : [];
  } catch {
    return [];
  }
}

export default function Featured({ editing }: { editing: boolean }) {
  const symbols = useMarket((s) => s.symbols);
  const [chosen, setChosen] = useState(stored);
  const shown = featuredSymbols(chosen, symbols);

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
    // "topbar" gives the strip the navy of the dashboard bar in both themes
    <div role="group" aria-label="Pinned symbols" className="topbar grid shrink-0 grid-cols-2 gap-1.5 p-2">
      {shown.map((s, i) => editing ? (
        <label key={i} className="block min-w-0">
          <span className="mb-0.5 block text-[11px] text-muted">📌 Pin {i + 1}</span>
          <select className="field" value={s} onChange={(e) => pick(i, e.target.value)}>
            {symbols.filter((x) => x === s || !shown.includes(x)).map((x) => <option key={x}>{x}</option>)}
          </select>
        </label>
      ) : <Tile key={s} symbol={s} />)}
    </div>
  );
}

function Tile({ symbol: s }: { symbol: string }) {
  const q = useMarket((st) => st.quotes[s]);
  const digits = useMarket((st) => st.specs[s]?.digits ?? 5);
  const selected = useMarket((st) => st.selected === s);
  const ref = useWatch((st) => st.closes[s]);
  const change = dayChange(q?.b, ref, digits);
  const tone = !change || change.dir === 0 ? "text-muted" : change.dir > 0 ? "text-up" : "text-down";
  return (
    <button type="button" data-pinned={s} aria-current={selected || undefined}
      className={`min-w-0 rounded-md border px-2 py-1 text-left hover:bg-raised ${selected ? "border-accent bg-raised" : "border-line bg-white/5"}`}
      onClick={() => useMarket.getState().select(s)} onDoubleClick={() => useUi.getState().openOrder(s)}>
      <span className="flex items-baseline justify-between gap-1">
        <b className="truncate text-[13px]">{s}</b>
        <span className={`shrink-0 text-[11px] ${tone}`}>{change?.percent ?? "—"}</span>
      </span>
      <span className={`block truncate text-[13px] ${q?.st === "OK" ? tone : "text-muted"}`}>{q?.b ?? "—"}</span>
    </button>
  );
}
