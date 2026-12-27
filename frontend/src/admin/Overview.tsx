import { rupees, shown } from "../lib/currency";
import { money, signClass } from "../lib/num";

const cash = (v: string, currency: string) => money(shown(v, currency, true));
import { Card, ErrorText, Table, when, useLoad } from "./common";

interface Over {
  users: number; accounts: number; open_positions: number; ledger_drift: number;
  client_funds: { currency: string; balance: string; credit: string }[];
  house: { currency: string; purpose: string; kind: string; balance: string }[];
}
interface Perf {
  running: { clients: string; house: string; winning_accounts: number; losing_accounts: number; available: boolean };
  realized: { period: string; profit: string; swap: string; commission: string; client_net: string; house_result: string }[];
}
const PERIOD: Record<string, string> = { today: "Today", week: "Last 7 days", month: "Last 30 days", all: "All time" };
interface Risk { login: number; group: string; currency: string; equity: string; margin: string; margin_level: string | null; margin_call_active: boolean }
interface Expo { symbol: string; client_buy_lots: string; client_sell_lots: string; house_net_lots: string; positions: number }
interface Ev { id: number; login: number; type: string; margin_level: string | null; at: string }

export default function Overview() {
  const o = useLoad<Over>("/api/v1/admin/overview", 5000);
  const risk = useLoad<Risk[]>("/api/v1/admin/risk/accounts?limit=15", 5000);
  const expo = useLoad<Expo[]>("/api/v1/admin/risk/exposure", 5000);
  const events = useLoad<Ev[]>("/api/v1/admin/risk/events?limit=15", 5000);
  const perf = useLoad<Perf>("/api/v1/admin/performance", 5000);
  const d = o.data;
  const p = perf.data;
  return (
    <div className="grid gap-3 lg:grid-cols-2">
      <div className="lg:col-span-2">
        <ErrorText text={o.error || risk.error || expo.error || events.error || perf.error} />
        {p && (
          <div className="mb-3 grid gap-3 lg:grid-cols-[1fr_2fr]">
            <section aria-label="Running profit and loss" className="rounded border border-line bg-panel px-4 py-3">
              <div className="text-muted">Running profit / loss of clients (open trades)</div>
              <b className={`text-2xl ${signClass(p.running.clients)}`}>{p.running.available ? `${rupees(p.running.clients)} INR` : "—"}</b>
              <div className="mt-1 text-muted">House side: <b className={signClass(p.running.house)}>{p.running.available ? `${rupees(p.running.house)} INR` : "—"}</b></div>
              <div className="mt-1 text-muted">{p.running.winning_accounts} accounts in profit · {p.running.losing_accounts} in loss</div>
            </section>
            <Card title="Total profit / loss of clients (closed trades, INR)">
              <Table label="Realized results" head={["Period", "Client profit", "Swap", "Commission", "Client net", "House result"]}>
                {p.realized.map((r) => (
                  <tr key={r.period}><td className="td">{PERIOD[r.period] ?? r.period}</td>
                    <td className={`td ${signClass(r.profit)}`}>{rupees(r.profit)}</td><td className={`td ${signClass(r.swap)}`}>{rupees(r.swap)}</td>
                    <td className="td">{rupees(r.commission)}</td><td className={`td font-bold ${signClass(r.client_net)}`}>{rupees(r.client_net)}</td>
                    <td className={`td font-bold ${signClass(r.house_result)}`}>{rupees(r.house_result)}</td></tr>
                ))}
              </Table>
              <p className="mt-1 text-[11px] text-muted">Client net = profit + swap − commission. House result is the opposite: what clients lose, the house keeps. Shown in rupees at 1 USD = ₹100.</p>
            </Card>
          </div>
        )}
        {d && (
          <div className="flex flex-wrap gap-3">
            {([["Users", d.users], ["Accounts", d.accounts], ["Open positions", d.open_positions]] as const).map(([k, v]) => (
              <div key={k} className="rounded border border-line bg-panel px-4 py-2"><div className="text-muted">{k}</div><b className="text-lg">{v}</b></div>
            ))}
            <div className={`rounded border px-4 py-2 ${d.ledger_drift ? "border-down bg-sell/20" : "border-line bg-panel"}`}>
              <div className="text-muted">Ledger check</div>
              <b className={`text-lg ${d.ledger_drift ? "text-down" : "text-up"}`}>{d.ledger_drift ? `${d.ledger_drift} ACCOUNTS DRIFTED` : "Balanced"}</b>
            </div>
          </div>
        )}
      </div>
      <Card title="Client funds">
        <Table label="Client funds" head={["Currency", "Balances", "Credit"]} empty={d?.client_funds.length === 0}>
          {d?.client_funds.map((c) => <tr key={c.currency}><td className="td">INR</td><td className="td">{cash(c.balance, c.currency)}</td><td className="td">{cash(c.credit, c.currency)}</td></tr>)}
        </Table>
      </Card>
      <Card title="House ledger">
        <Table label="House ledger" head={["Account", "Currency", "Kind", "Balance"]}>
          {d?.house.filter((h) => Number(h.balance) !== 0).map((h) => (
            <tr key={h.currency + h.purpose}><td className="td">{h.purpose.replace("HOUSE_", "")}</td><td className="td">INR</td>
              <td className="td text-muted">{h.kind}</td><td className={`td ${signClass(h.balance)}`}>{cash(h.balance, h.currency)}</td></tr>
          ))}
        </Table>
      </Card>
      <Card title="Accounts closest to stop-out">
        <Table label="Accounts at risk" head={["Account", "Group", "Equity", "Margin", "Level"]} empty={risk.data?.length === 0}>
          {risk.data?.map((r) => (
            <tr key={r.login} className={r.margin_call_active ? "bg-warn/10" : ""}><td className="td">{r.login}</td><td className="td">{r.group}</td>
              <td className="td">{cash(r.equity, r.currency)}</td><td className="td">{cash(r.margin, r.currency)}</td>
              <td className={`td ${r.margin_call_active ? "font-bold text-warn" : ""}`}>{r.margin_level ? `${r.margin_level}%` : "—"}</td></tr>
          ))}
        </Table>
      </Card>
      <Card title="B-book exposure (standard lots)">
        <Table label="Exposure" head={["Symbol", "Clients buy", "Clients sell", "House net", "Positions"]} empty={expo.data?.length === 0}>
          {expo.data?.map((e) => (
            <tr key={e.symbol}><td className="td">{e.symbol}</td><td className="td">{e.client_buy_lots}</td><td className="td">{e.client_sell_lots}</td>
              <td className={`td ${signClass(e.house_net_lots)}`}>{e.house_net_lots}</td><td className="td">{e.positions}</td></tr>
          ))}
        </Table>
      </Card>
      <div className="lg:col-span-2">
        <Card title="Latest risk events">
          <Table label="Risk events" head={["Time (UTC)", "Account", "Event", "Margin level"]} empty={events.data?.length === 0}>
            {events.data?.map((e) => <tr key={e.id}><td className="td">{when(e.at)}</td><td className="td">{e.login}</td><td className="td">{e.type}</td><td className="td">{e.margin_level ?? "—"}</td></tr>)}
          </Table>
        </Card>
      </div>
    </div>
  );
}
