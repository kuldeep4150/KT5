/* Every client's open positions on one page: one row per position, with the client and account figures in line. */
import { useMemo, useState } from "react";
import { api } from "../api/client";
import { shown } from "../lib/currency";
import { D, money, signClass } from "../lib/num";
import { ErrorText, useLoad, when, why } from "./common";

interface Row {
  ticket: number; login: number; name: string; email: string; group: string; currency: string; leverage: number;
  symbol: string; side: "BUY" | "SELL"; volume: string; price_open: string; price_current: string | null;
  sl: string | null; tp: string | null; profit: string | null; swap: string; commission: string; margin: string;
  opened_at: string; balance: string; credit: string; equity: string; free_margin: string; margin_level: string | null;
}

const rs = (v: string | null | undefined, c: string) => money(shown(v, c, true));

const HEAD = ["Ticket", "Account", "Client", "Email", "Group", "Symbol", "Side", "Lots", "Open price", "Current", "S/L", "T/P",
  "Profit", "Swap", "Commission", "Margin", "Opened (UTC)", "Balance", "Credit", "Equity", "Free margin", "Margin level", "Leverage", "Currency", ""];

export default function Positions() {
  const { data, error, reload } = useLoad<Row[]>("/api/v1/admin/positions", 3000);
  const [busy, setBusy] = useState<number | null>(null);
  const [fail, setFail] = useState("");
  const forceClose = async (r: Row) => {
    if (!window.confirm(`Force close #${r.ticket} (${r.symbol}, ${r.volume} lots, account ${r.login}) at the live market price?`)) return;
    setBusy(r.ticket); setFail("");
    try { await api.post(`/api/v1/admin/accounts/${r.login}/positions/${r.ticket}/close`, { comment: "Force close from Positions page" }); reload(); }
    catch (e) { setFail(why(e)); } finally { setBusy(null); }
  };
  const [q, setQ] = useState("");
  const rows = useMemo(() => {
    const needle = q.trim().toLowerCase();
    return (data ?? []).filter((r) => !needle || [r.login, r.name, r.email, r.symbol, r.group, r.ticket].some((v) => String(v).toLowerCase().includes(needle)));
  }, [data, q]);
  const totals = useMemo(() => {
    let sum = D(0);
    for (const r of rows) if (r.profit !== null) sum = sum.plus(shown(r.profit, r.currency, true) ?? 0);
    return rows.length ? [["INR", sum] as const] : [];
  }, [rows]);
  const clients = new Set(rows.map((r) => r.login)).size;

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-3">
        <input className="field w-64" type="search" placeholder="Search account, client, symbol…" aria-label="Search positions" value={q} onChange={(e) => setQ(e.target.value)} />
        <span><b>{rows.length}</b> positions · <b>{clients}</b> accounts</span>
        {totals.map(([cur, v]) => (
          <span key={cur}>Running P/L <b className={signClass(v.toFixed(2))}>{money(v.toFixed(2))} {cur}</b></span>
        ))}
        <span className="ml-auto text-muted">Updates every 3 seconds</span>
      </div>
      <ErrorText text={error} />
      <ErrorText text={fail} />
      <div className="overflow-x-auto rounded border border-line">
        <table className="w-full border-collapse" aria-label="Open positions of all clients">
          <thead><tr>{HEAD.map((h, i) => <th key={h} className={`th ${i >= 2 && i <= 6 ? "!text-left" : ""}`}>{h}</th>)}</tr></thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.ticket} className="border-t border-line/60 hover:bg-raised/50">
                <td className="td">{r.ticket}</td><td className="td">{r.login}</td><td className="td !text-left">{r.name}</td><td className="td !text-left">{r.email}</td>
                <td className="td !text-left">{r.group}</td><td className="td !text-left font-semibold">{r.symbol}</td>
                <td className={`td !text-left font-semibold ${r.side === "BUY" ? "text-buy" : "text-down"}`}>{r.side.toLowerCase()}</td>
                <td className="td">{r.volume}</td><td className="td">{r.price_open}</td><td className="td">{r.price_current ?? "—"}</td>
                <td className="td">{r.sl ?? "—"}</td><td className="td">{r.tp ?? "—"}</td>
                <td className={`td font-semibold ${signClass(shown(r.profit ?? "0", r.currency, true) ?? "0")}`}>{rs(r.profit, r.currency)}</td>
                <td className="td">{rs(r.swap, r.currency)}</td><td className="td">{rs(r.commission, r.currency)}</td><td className="td">{rs(r.margin, r.currency)}</td>
                <td className="td">{when(r.opened_at)}</td><td className="td">{rs(r.balance, r.currency)}</td><td className="td">{rs(r.credit, r.currency)}</td>
                <td className="td">{rs(r.equity, r.currency)}</td><td className="td">{rs(r.free_margin, r.currency)}</td>
                <td className="td">{r.margin_level === null ? "—" : `${r.margin_level}%`}</td><td className="td">1:{r.leverage}</td><td className="td">INR</td>
                <td className="td"><button className="btn py-0" disabled={busy === r.ticket} aria-label={`Force close ${r.ticket}`} onClick={() => forceClose(r)}>Force close</button></td>
              </tr>
            ))}
            {rows.length === 0 && <tr><td colSpan={HEAD.length} className="p-3 text-center text-muted">No open positions</td></tr>}
          </tbody>
        </table>
      </div>
    </div>
  );
}
