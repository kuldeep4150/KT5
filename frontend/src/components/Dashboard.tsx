/* The start screen: the account at a glance and price cards by market. */
import type { Spec } from "../api/types";
import { money, signClass } from "../lib/num";
import { dayChange } from "../lib/watch";
import { useMarket } from "../store/market";
import { useTrading } from "../store/trading";
import { useUi } from "../store/ui";
import { useWatch } from "../store/watch";
import { Stats } from "./ui";

const GROUPS: [string, string][] = [
  ["FOREX", "Forex"], ["METAL", "Metals"], ["CRYPTO", "Crypto"], ["INDEX", "Indices"], ["COMMODITY", "Commodities"],
];

export default function Dashboard() {
  const symbols = useMarket((s) => s.symbols);
  const specs = useMarket((s) => s.specs);
  const state = useTrading((s) => s.state);
  const positions = useTrading((s) => s.positions.length);
  const orders = useTrading((s) => s.orders.length);
  const known = new Set(GROUPS.map(([k]) => k));
  const sections = [...GROUPS, ["", "Other markets"] as [string, string]]
    .map(([key, title]) => ({
      title,
      list: symbols.filter((s) => { const c = specs[s]?.asset_class ?? ""; return key ? c === key : !known.has(c); }),
    }))
    .filter((g) => g.list.length);

  return (
    <section className="h-full overflow-auto bg-bg" aria-label="Dashboard">
      <Stats label="Account at a glance" items={[
        ["Balance", `${money(state?.balance)} ${state?.currency ?? ""}`],
        ["Equity", money(state?.equity)],
        ["Available margin", money(state?.free_margin)],
        ["Unrealised P/L", money(state?.floating), signClass(state?.floating)],
        ["Open positions", String(positions)],
        ["Pending orders", String(orders)],
      ]} />
      {sections.map((g) => (
        <div key={g.title} className="px-3 pb-3">
          <h2 className="py-2 text-sm font-semibold">{g.title}</h2>
          <ul className="grid grid-cols-[repeat(auto-fill,minmax(13rem,1fr))] gap-2">
            {g.list.map((s) => specs[s] && <Card key={s} spec={specs[s]} />)}
          </ul>
        </div>
      ))}
      {!symbols.length && <p className="p-4 text-center text-muted">Loading markets…</p>}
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
    <li className="rounded-lg border border-line bg-panel p-3" data-card={s}>
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <button className="text-sm font-semibold hover:text-accent" onClick={show}>{s}</button>
          <div className="truncate text-[11px] text-muted">{spec.description}</div>
        </div>
        {q && q.st !== "OK" && <span className="rounded bg-warn/20 px-1 text-[10px] text-warn">{q.st}</span>}
      </div>
      <div className="mt-2 flex items-baseline justify-between gap-2">
        <span className={`text-lg font-semibold ${q?.st === "OK" ? "" : "text-muted"}`}>{q?.b ?? "—"}</span>
        <span className={tone}>{change ? `${change.dir > 0 ? "▲" : change.dir < 0 ? "▼" : ""} ${change.percent}` : "—"}</span>
      </div>
      <div className="flex justify-between text-[11px] text-muted"><span>H {q?.h ?? "—"}</span><span>L {q?.l ?? "—"}</span></div>
      <div className="mt-2 grid grid-cols-3 gap-1">
        <button className="rounded bg-buy py-1 font-semibold text-white disabled:opacity-40" disabled={login === null}
          aria-label={`Buy ${s} from dashboard`} onClick={() => order("BUY")}>Buy</button>
        <button className="rounded bg-sell py-1 font-semibold text-white disabled:opacity-40" disabled={login === null}
          aria-label={`Sell ${s} from dashboard`} onClick={() => order("SELL")}>Sell</button>
        <button className="btn" aria-label={`Open ${s} chart`} onClick={show}>Chart</button>
      </div>
    </li>
  );
}
