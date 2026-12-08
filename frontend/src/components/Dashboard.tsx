/* The start screen: the account at a glance and price cards by market. */
import type { Spec } from "../api/types";
import { signClass } from "../lib/num";
import { dayChange } from "../lib/watch";
import { useCash } from "../store/currency";
import { useMarket } from "../store/market";
import { useTrading } from "../store/trading";
import { useUi } from "../store/ui";
import { useWatch } from "../store/watch";
import { Icon } from "./Icon";
import { Stats } from "./ui";
import { useFund } from "./Wallet";

const GROUPS: [string, string][] = [
  ["FOREX", "Forex"], ["METAL", "Metals"], ["CRYPTO", "Crypto"], ["INDEX", "Indices"], ["COMMODITY", "Commodities"],
];

export default function Dashboard() {
  const symbols = useMarket((s) => s.symbols);
  const specs = useMarket((s) => s.specs);
  const state = useTrading((s) => s.state);
  const cash = useCash();
  const fund = useFund();
  const positions = useTrading((s) => s.positions.length);
  const orders = useTrading((s) => s.orders.length);
  const hidden = useWatch((s) => s.dashHidden);
  const { setDashboard, resetDashboard } = useWatch.getState();
  const removed = symbols.filter((s) => hidden.includes(s));
  const known = new Set(GROUPS.map(([k]) => k));
  const sections = [...GROUPS, ["", "Other markets"] as [string, string]]
    .map(([key, title]) => ({
      title,
      list: symbols.filter((s) => { const c = specs[s]?.asset_class ?? ""; return !hidden.includes(s) && (key ? c === key : !known.has(c)); }),
    }))
    .filter((g) => g.list.length);

  return (
    <section className="h-full overflow-auto bg-bg" aria-label="Dashboard">
      <Stats label="Account at a glance" items={[
        ["Available fund", `${cash.text(fund.total)} ${cash.unit}`],
        ["Equity", cash.text(fund.equity)],
        ["Available margin", cash.text(fund.free)],
        ["Unrealised P/L", cash.text(state?.floating), signClass(state?.floating)],
        ["Open positions", String(positions)],
        ["Pending orders", String(orders)],
      ]} />
      <div className="flex flex-wrap items-center justify-end gap-2 px-3 max-md:gap-1 max-md:px-1.5">
        <select className="field w-72 max-w-full" aria-label="Add symbol to the dashboard" value="" disabled={!removed.length}
          onChange={(e) => { if (e.target.value) setDashboard(e.target.value, true); }}>
          <option value="">{removed.length ? "+ Add symbol…" : "All symbols are shown"}</option>
          {removed.map((s) => <option key={s} value={s}>{s} — {specs[s]?.description}</option>)}
        </select>
        {removed.length > 0 && <button className="btn" onClick={resetDashboard}>Show all</button>}
      </div>
      {sections.map((g) => (
        <div key={g.title} className="px-3 pb-3 max-md:px-1.5 max-md:pb-1.5">
          <h2 className="py-2 text-sm font-semibold max-md:py-1 max-md:text-xs max-md:uppercase max-md:tracking-wide max-md:text-muted">{g.title}</h2>
          <ul className="grid grid-cols-[repeat(auto-fill,minmax(13rem,1fr))] gap-2 max-md:grid-cols-2 max-md:gap-1.5">
            {g.list.map((s) => specs[s] && <Card key={s} spec={specs[s]} />)}
          </ul>
        </div>
      ))}
      {!symbols.length && <p className="p-4 text-center text-muted">Loading markets…</p>}
      {symbols.length > 0 && !sections.length && <p className="p-4 text-center text-muted">No symbols here. Add one with “+ Add symbol”.</p>}
    </section>
  );
}

function Card({ spec }: { spec: Spec }) {
  const s = spec.symbol;
  const q = useMarket((st) => st.quotes[s]);
  const ref = useWatch((st) => st.closes[s]);
  const login = useTrading((st) => st.login);
  const change = dayChange(q?.b, ref, spec.digits);
  const tone = !change || change.dir === 0 ? "text-muted" : change.dir > 0 ? "text-up" : "text-down";
  const show = () => { useMarket.getState().select(s); useUi.getState().setPage("trade"); };
  const order = (side: "BUY" | "SELL") => { useMarket.getState().select(s); useUi.getState().openOrder(s, side); };

  return (
    <li className="min-w-0 rounded-lg border border-line bg-panel p-3 max-md:p-1.5" data-card={s}>
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <button className="text-sm font-semibold hover:text-accent" onClick={show}>{s}</button>
          <div className="truncate text-[11px] text-muted max-md:hidden">{spec.description}</div>
        </div>
        <span className="flex shrink-0 items-center gap-1">
          {q && q.st !== "OK" && <span className="rounded bg-warn/20 px-1 text-[10px] text-warn">{q.st}</span>}
          <button className="rounded p-1 text-sell hover:bg-sell/10" aria-label={`Delete ${s} from the dashboard`} title="Delete from the dashboard"
            onClick={() => useWatch.getState().setDashboard(s, false)}><Icon name="trash" size={15} /></button>
        </span>
      </div>
      <div className="mt-2 flex items-baseline justify-between gap-2 max-md:mt-0.5">
        <span className={`text-lg font-semibold max-md:text-[15px] ${q?.st === "OK" ? "" : "text-muted"}`}>{q?.b ?? "—"}</span>
        <span className={tone}>{change ? `${change.dir > 0 ? "▲" : change.dir < 0 ? "▼" : ""} ${change.percent}` : "—"}</span>
      </div>
      <div className="flex justify-between text-[11px] text-muted"><span>H {q?.h ?? "—"}</span><span>L {q?.l ?? "—"}</span></div>
      <div className="mt-2 grid grid-cols-3 gap-1 max-md:mt-1">
        <button className="rounded bg-buy py-1 font-semibold text-white disabled:opacity-40" disabled={login === null}
          aria-label={`Buy ${s} from dashboard`} onClick={() => order("BUY")}>Buy</button>
        <button className="rounded bg-sell py-1 font-semibold text-white disabled:opacity-40" disabled={login === null}
          aria-label={`Sell ${s} from dashboard`} onClick={() => order("SELL")}>Sell</button>
        <button className="btn flex items-center justify-center text-accent" aria-label={`Open ${s} chart`} title="Chart" onClick={show}>
          <Icon name="trend" size={18} />
        </button>
      </div>
    </li>
  );
}
