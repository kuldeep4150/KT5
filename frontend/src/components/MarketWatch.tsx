import { useState } from "react";
import { exactVolume, splitPrice, stepVolume } from "../lib/num";
import { dayChange, LISTS, members, visibleSymbols } from "../lib/watch";
import { useMarket, type LiveQuote } from "../store/market";
import { useTrading } from "../store/trading";
import { useUi } from "../store/ui";
import { useWatch } from "../store/watch";
import { Modal, Stepper } from "./ui";

const flash = (d: number) => (d > 0 ? "flash-up" : d < 0 ? "flash-down" : "");
const tone = (d: number) => (d > 0 ? "text-up" : d < 0 ? "text-down" : "text-ink");

export default function MarketWatch() {
  const symbols = useMarket((s) => s.symbols);
  const specs = useMarket((s) => s.specs);
  const selected = useMarket((s) => s.selected);
  const q = useMarket((s) => s.quotes[s.selected]);
  const { main, lists, active, show, add, restore } = useWatch();
  const [search, setSearch] = useState("");
  const [editing, setEditing] = useState(false);
  const shown = visibleSymbols(symbols, { main, lists }, active, search, (s) => specs[s]?.description ?? "");
  const absent = symbols.filter((s) => !members(symbols, { main, lists }, active).includes(s));

  return (
    <div className="flex h-full flex-col bg-panel">
      <div className="flex shrink-0 gap-1.5 border-b border-line p-2">
        <input className="field" type="search" aria-label="Search symbols" placeholder="Search symbols…"
          value={search} onChange={(e) => setSearch(e.target.value)} />
        <button type="button" className={`btn shrink-0 ${editing ? "border-accent bg-accent/15" : ""}`} aria-pressed={editing}
          title="Delete and arrange symbols" onClick={() => { setEditing(!editing); setSearch(""); }}>
          {editing ? "Done" : "Edit"}
        </button>
      </div>
      <ul className="min-h-0 flex-1 overflow-auto" aria-label="Market Watch">
        {shown.map((s, i) => <Row key={s} symbol={s} editing={editing && !search}
          first={i === 0} last={i === shown.length - 1} />)}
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
      <OneClick symbol={selected} q={q} />
    </div>
  );
}

function Row({ symbol: s, editing, first, last }: { symbol: string; editing: boolean; first: boolean; last: boolean }) {
  const q = useMarket((st) => st.quotes[s]);
  const spec = useMarket((st) => st.specs[s]);
  const selected = useMarket((st) => st.selected === s);
  const select = useMarket((st) => st.select);
  const openOrder = useUi((st) => st.openOrder);
  const ref = useWatch((st) => st.closes[s]);
  const live = q?.st === "OK";
  const change = dayChange(q?.b, ref, spec?.digits ?? 5);
  const price = (v: string | undefined, d: number) => (
    // the key restarts the flash animation on every change
    <span key={v} className={`rounded px-0.5 ${live ? `${tone(d)} ${flash(d)}` : "text-muted"}`}>{v ?? "—"}</span>
  );

  return (
    <li data-symbol={s} onClick={() => select(s)} onDoubleClick={() => openOrder(s)} aria-current={selected || undefined}
      className={`group cursor-pointer border-b border-line/60 px-2.5 py-1.5 ${selected ? "bg-raised" : "hover:bg-raised/60"}`}>
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <button className="text-[13px] font-semibold" onClick={() => select(s)}>{s}</button>
          {q && !live && <span className="ml-1 rounded bg-warn/20 px-1 text-[10px] text-warn">{q.st}</span>}
          <div className="truncate text-[11px] text-muted">{spec?.description}</div>
        </div>
        <div className="shrink-0 text-right">
          <div className="text-[13px]">{price(q?.b, q?.bidDir ?? 0)} <span className="text-muted">/</span> {price(q?.a, q?.askDir ?? 0)}</div>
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
      <button className="btn py-0" aria-label={`${s} chart`} onClick={() => { useMarket.getState().select(s); useUi.getState().setPage("trade"); }}>Chart</button>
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
          <button className="btn px-1.5 py-0" aria-label={`Delete ${s} from ${LISTS[active]}`} title="Delete from this list"
            onClick={() => remove(active, s)}>✕</button>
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
      <button className="btn ml-auto py-0 text-down" aria-label={`Delete ${s} from ${LISTS[active]}`}
        onClick={() => remove(active, s)}>✕ Delete</button>
    </>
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
