import { useEffect, useRef, useState } from "react";
import { closedNow } from "../lib/hours";
import { useIsMobile } from "../mobile/useIsMobile";
import { dayChange, LISTS, members, visibleSymbols } from "../lib/watch";
import { useMarket } from "../store/market";
import { useTrading } from "../store/trading";
import { useUi } from "../store/ui";
import { useWatch } from "../store/watch";
import Featured from "./Featured";
import { Icon } from "./Icon";

const flash = (d: number) => (d > 0 ? "flash-up" : d < 0 ? "flash-down" : "");
const tone = (d: number) => (d > 0 ? "text-up" : d < 0 ? "text-down" : "text-ink");

// One steady element per price: the flash is restarted by script, so nothing is
// added or removed in the page while prices tick (browser translators and
// extensions leave old numbers behind when nodes are swapped).
function Price({ v, d, live }: { v: string | undefined; d: number; live: boolean }) {
  const el = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    const n = el.current;
    if (!n || !live || !d) return;
    n.classList.remove("flash-up", "flash-down");
    void n.offsetWidth;
    n.classList.add(d > 0 ? "flash-up" : "flash-down");
  }, [v, d, live]);
  return <span ref={el} translate="no" className={`rounded px-0.5 ${live ? tone(d) : "text-muted"}`}>{v ?? "—"}</span>;
}

export default function MarketWatch() {
  const symbols = useMarket((s) => s.symbols);
  const specs = useMarket((s) => s.specs);
  const { main, lists, active, show, add, restore, relocate, clear } = useWatch();
  const [drag, setDrag] = useState<string | null>(null); // the symbol being dragged
  const [over, setOver] = useState<string | null>(null); // the symbol it is hovering over
  const [search, setSearch] = useState("");
  const [editing, setEditing] = useState(false);
  const shown = visibleSymbols(symbols, { main, lists }, active, search, (s) => specs[s]?.description ?? "");
  const inList = members(symbols, { main, lists }, active);
  const absent = symbols.filter((s) => !inList.includes(s));

  return (
    <div className="flex h-full flex-col bg-panel">
      <Featured editing={editing} />
      <div className="flex shrink-0 gap-1.5 border-b border-line p-2">
        <input className="field" type="search" aria-label="Search symbols" placeholder="Search symbols…"
          value={search} onChange={(e) => setSearch(e.target.value)} />
        <button type="button" className={`btn shrink-0 ${editing ? "border-accent bg-accent/15" : ""}`} aria-pressed={editing}
          title="Change pinned symbols, delete and arrange" onClick={() => { setEditing(!editing); setSearch(""); }}>
          {editing ? "Done" : "Edit"}
        </button>
      </div>
      <ul className="min-h-0 flex-1 overflow-auto" aria-label="Market Watch">
        {shown.map((s, i) => <Row key={s} symbol={s} editing={editing && !search}
          pin={search ? (inList.includes(s) ? "in" : () => add(active, s)) : undefined} listName={LISTS[active]}
          first={i === 0} last={i === shown.length - 1}
          dnd={search ? undefined : {
            over: over === s && drag !== null && drag !== s,
            start: () => setDrag(s),
            enter: () => setOver(s),
            drop: () => { if (drag) relocate(symbols, active, drag, s); setDrag(null); setOver(null); },
            end: () => { setDrag(null); setOver(null); },
          }} />)}
        {shown.length === 0 && (
          <li className="p-4 text-center text-muted">
            {search ? "No symbol matches" : symbols.length ? "This list is empty. Add a symbol below." : "No symbols"}
          </li>
        )}
      </ul>
      {/* as in MT5: the bottom line of the list adds a symbol */}
      <div className="flex shrink-0 gap-1.5 border-t border-line px-2 py-1">
        <select className="field py-0.5" aria-label={`Add symbol to ${LISTS[active]}`} value="" disabled={!absent.length}
          onChange={(e) => { if (e.target.value) { add(active, e.target.value); setSearch(""); } }}>
          <option value="">{absent.length ? "+ Add symbol…" : "All symbols are in this list"}</option>
          {absent.map((s) => <option key={s} value={s}>{s} — {specs[s]?.description}</option>)}
        </select>
        {editing && shown.length > 0 && !search && (
          <button type="button" className="btn shrink-0 py-0.5" title="Remove every symbol from this list"
            onClick={() => { if (window.confirm(`Clear all symbols from ${LISTS[active]}?`)) clear(symbols, active); }}>Clear list</button>
        )}
        {editing && active === 0 && (
          <button type="button" className="btn shrink-0 py-0.5" title="Show every symbol in the standard order" onClick={restore}>Reset</button>
        )}
      </div>
      <div role="tablist" aria-label="Watchlists" className="flex shrink-0 border-t border-line">
        {LISTS.map((name, i) => (
          <button key={name} role="tab" aria-selected={active === i} className={`tab flex-1 ${active === i ? "tab-on" : ""}`}
            onClick={() => { show(i); setSearch(""); }}>
            {name}
          </button>
        ))}
      </div>
    </div>
  );
}

interface Dnd { over: boolean; start(): void; enter(): void; drop(): void; end(): void }

function Row({ symbol: s, editing, first, last, dnd, pin, listName }: {
  symbol: string; editing: boolean; first: boolean; last: boolean; dnd?: Dnd; pin?: "in" | (() => void); listName: string;
}) {
  const q = useMarket((st) => st.quotes[s]);
  const spec = useMarket((st) => st.specs[s]);
  const selected = useMarket((st) => st.selected === s);
  const select = useMarket((st) => st.select);
  const openOrder = useUi((st) => st.openOrder);
  const ref = useWatch((st) => st.closes[s]);
  const phone = useIsMobile();
  const trading = useTrading((st) => st.login !== null) && spec?.trade_mode !== "DISABLED";
  const live = q?.st === "OK";
  const shut = !live && closedNow(spec, Date.now());
  const change = dayChange(q?.b, ref, spec?.digits ?? 5);
  const price = (v: string | undefined, d: number) => <Price v={v} d={d} live={live} />;

  return (
    <li data-symbol={s} onClick={() => select(s)} onDoubleClick={() => openOrder(s)} aria-current={selected || undefined}
      draggable title="Drag onto the chart to open it" // also to move the symbol up or down when the list is not filtered
      onDragStart={(e) => { e.dataTransfer.effectAllowed = "copyMove"; e.dataTransfer.setData("text/plain", s); dnd?.start(); }}
      onDragOver={(e) => { if (!dnd) return; e.preventDefault(); e.dataTransfer.dropEffect = "move"; dnd.enter(); }}
      onDrop={(e) => { if (!dnd) return; e.preventDefault(); dnd.drop(); }}
      onDragEnd={() => dnd?.end()}
      className={`group cursor-pointer border-b border-line/60 px-2.5 py-1.5 ${selected ? "bg-raised" : "hover:bg-raised/60"} ${dnd?.over ? "border-t-2 border-t-accent" : ""}`}>
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <button className="text-[13px] font-semibold" onClick={() => select(s)}>{s}</button>
          {/* a search result that is not in the chosen list: one tap on + puts it there */}
          {typeof pin === "function" && (
            <button className="ml-1.5 rounded-full bg-accent px-2 text-[13px] font-bold leading-5 text-white"
              aria-label={`Add ${s} to ${listName}`} title={`Add to ${listName}`}
              onClick={(e) => { e.stopPropagation(); pin(); }}>+ Add</button>
          )}
          {pin === "in" && <span className="ml-1.5 text-[11px] text-up" title={`In ${listName}`}>✓ in {listName}</span>}
          {q && !live && (shut
            ? <span className="ml-1 rounded bg-raised px-1 text-[10px] text-muted" title="Market closed: prices resume when it opens">Closed</span>
            : <span className="ml-1 rounded bg-warn/20 px-1 text-[10px] text-warn">{q.st}</span>)}
          <div className="truncate text-[11px] text-muted">{spec?.description}</div>
        </div>
        <div className="shrink-0 text-right">
          {phone ? (
            // one tap on a price opens the order with that side already chosen
            <div className="flex gap-1" onClick={(e) => e.stopPropagation()}>
              <button className="min-w-[4.5rem] rounded bg-sell/15 px-1.5 py-0.5 text-[13px] disabled:opacity-60" disabled={!trading || !live}
                aria-label={`Sell ${s}`} onClick={() => { select(s); openOrder(s, "SELL"); }}>{price(q?.b, q?.bidDir ?? 0)}</button>
              <button className="min-w-[4.5rem] rounded bg-buy/15 px-1.5 py-0.5 text-[13px] disabled:opacity-60" disabled={!trading || !live}
                aria-label={`Buy ${s}`} onClick={() => { select(s); openOrder(s, "BUY"); }}>{price(q?.a, q?.askDir ?? 0)}</button>
            </div>
          ) : (
            <div className="text-[13px]">{price(q?.b, q?.bidDir ?? 0)} <span className="text-muted">/</span> {price(q?.a, q?.askDir ?? 0)}</div>
          )}
          <div className={`text-[11px] ${!change || change.dir === 0 ? "text-muted" : tone(change.dir)}`}>
            {change ? `${change.diff} (${change.percent})` : "—"}
          </div>
        </div>
      </div>
      {/* actions: on the chosen row, on hover, and whenever the keyboard is inside the row */}
      <div className={`mt-1 items-center gap-1 ${editing || selected ? "flex" : "hidden group-focus-within:flex group-hover:flex"}`}
        onClick={(e) => e.stopPropagation()} onDoubleClick={(e) => e.stopPropagation()}>
        {editing ? <Arrange symbol={s} first={first} last={last} /> : <Actions symbol={s} />}
      </div>
      {selected && !editing && (
        <dl className="mt-1 flex justify-between gap-2 text-[11px]" aria-label={`${s} market details`}>
          {([["Bid", q?.b], ["Ask", q?.a], ["Spread", q?.sp], ["High", q?.h], ["Low", q?.l]] as const).map(([k, v]) => (
            <div key={k}><dt className="text-muted">{k}</dt><dd>{v ?? "—"}</dd></div>
          ))}
        </dl>
      )}
    </li>
  );
}

function Actions({ symbol: s }: { symbol: string }) {
  const openOrder = useUi((st) => st.openOrder);
  const login = useTrading((st) => st.login);
  const { lists, active, toggle, remove } = useWatch();
  const [choosing, setChoosing] = useState(false);
  const open = (side: "BUY" | "SELL") => { useMarket.getState().select(s); openOrder(s, side); };

  return (
    <>
      <button className="rounded bg-buy px-3 py-0.5 font-semibold text-white disabled:opacity-40" disabled={login === null}
        aria-label={`Buy ${s}`} onClick={() => open("BUY")}>Buy</button>
      <button className="rounded bg-sell px-3 py-0.5 font-semibold text-white disabled:opacity-40" disabled={login === null}
        aria-label={`Sell ${s}`} onClick={() => open("SELL")}>Sell</button>
      <button className="btn flex items-center px-2 py-0.5 text-accent" aria-label={`${s} chart`} title="Chart"
        onClick={() => { useMarket.getState().select(s); useUi.getState().setPage("trade"); }}><Icon name="trend" size={16} /></button>
      <span className="ml-auto flex items-center gap-1">
        <button className="btn px-1.5 py-0" aria-label={`Price alert for ${s}`} title="Price alert"
          onClick={() => useUi.getState().openAlert(s)}>🔔</button>
        {choosing && [1, 2, 3].map((i) => (
          <button key={i} className={`btn px-1.5 py-0 ${lists[i - 1].includes(s) ? "border-accent bg-accent text-white" : ""}`}
            aria-label={`${s} in ${LISTS[i]}`} aria-pressed={lists[i - 1].includes(s)} onClick={() => toggle(i, s)}>{i}</button>
        ))}
        <button className="btn px-1.5 py-0" aria-label={`Add ${s} to a list`} aria-expanded={choosing} title="Add to a list"
          onClick={() => setChoosing(!choosing)}>{lists.some((l) => l.includes(s)) ? "★" : "☆"}</button>
        {(active === 0 || lists[active - 1].includes(s)) && (
          <button className="rounded p-1 text-sell hover:bg-sell/10" aria-label={`Delete ${s} from ${LISTS[active]}`} title="Delete from this list"
            onClick={() => remove(active, s)}><Icon name="trash" size={16} /></button>
        )}
      </span>
    </>
  );
}

/** Edit mode: move a symbol up or down, or delete it from the list. */
function Arrange({ symbol: s, first, last }: { symbol: string; first: boolean; last: boolean }) {
  const tradable = useMarket((st) => st.symbols);
  const { active, move, remove } = useWatch();
  return (
    <>
      <button className="btn px-3 py-0" aria-label={`Move ${s} up`} disabled={first} onClick={() => move(tradable, active, s, -1)}>▲</button>
      <button className="btn px-3 py-0" aria-label={`Move ${s} down`} disabled={last} onClick={() => move(tradable, active, s, 1)}>▼</button>
      <button className="ml-auto rounded p-1 text-sell hover:bg-sell/10" aria-label={`Delete ${s} from ${LISTS[active]}`} title="Delete from this list"
        onClick={() => remove(active, s)}><Icon name="trash" size={18} /></button>
    </>
  );
}
