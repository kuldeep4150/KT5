/* Reports for the chosen account: trade history, profit and loss, ledger; filters and CSV export. */
import { useEffect, useState } from "react";
import { api } from "../api/client";
import type { Deal, LedgerLine } from "../api/types";
import { cashText, shown, unit } from "../lib/currency";
import { money, signClass } from "../lib/num";
import { collect, periodRange, PERIODS, pnlBy, toCsv, totals, within, type Period } from "../lib/reports";
import { useCurrency } from "../store/currency";
import { useTrading } from "../store/trading";
import { Stats } from "./ui";

type Tab = "trades" | "pnl" | "ledger";
const TABS: [Tab, string][] = [["trades", "Trade history"], ["pnl", "Profit and loss"], ["ledger", "Ledger"]];
const time = (iso: string) => new Date(iso).toISOString().slice(0, 19).replace("T", " ");

interface Sheet { head: string[]; rows: (string | number | null)[][]; money: number[]; figures?: number[]; amounts: number[] } // money: coloured and formatted; figures: formatted only

function download(name: string, text: string) {
  // the marker at the start makes spreadsheet programs read the file as UTF-8
  const url = URL.createObjectURL(new Blob(["﻿", text], { type: "text/csv;charset=utf-8" }));
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export default function Reports() {
  const login = useTrading((s) => s.login);
  const currency = useTrading((s) => s.state?.currency ?? "");
  const inr = useCurrency((s) => s.inr);
  const [tab, setTab] = useState<Tab>("trades");
  const [period, setPeriod] = useState<Period>("week");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [symbol, setSymbol] = useState("");
  const [group, setGroup] = useState<"day" | "symbol">("day");
  const [data, setData] = useState<{ deals: Deal[]; ledger: LedgerLine[]; complete: boolean } | null>(null);
  const [error, setError] = useState("");
  const [reload, setReload] = useState(0);
  const range = periodRange(period, Date.now(), from, to);
  const since = range?.from;
  const ledgerTab = tab === "ledger";

  useEffect(() => {
    setData(null);
    setError("");
    if (login === null || since === undefined) return;
    let alive = true;
    const base = `/api/v1/accounts/${login}`;
    const load = ledgerTab
      ? collect((o) => api.get<LedgerLine[]>(`${base}/ledger?limit=500&offset=${o}`), (l) => l.posted_at, since)
          .then((r) => ({ deals: [], ledger: r.rows, complete: r.complete }))
      : collect((o) => api.get<Deal[]>(`${base}/deals?limit=500&offset=${o}`), (d) => d.executed_at, since)
          .then((r) => ({ deals: r.rows, ledger: [], complete: r.complete }));
    load.then((d) => alive && setData(d)).catch((e) => alive && setError(String(e.message ?? e)));
    return () => { alive = false; };
  }, [login, since, ledgerTab, reload]);

  const inRange = (data?.deals ?? []).filter((d) => range && within(d.executed_at, range));
  const symbols = [...new Set(inRange.map((d) => d.symbol))].sort();
  const deals = inRange.filter((d) => !symbol || d.symbol === symbol);
  const ledger = (data?.ledger ?? []).filter((l) => range && within(l.posted_at, range));
  const t = totals(deals);

  const source: Sheet = tab === "trades" ? {
    head: ["Deal", "Time (UTC)", "Entry", "Side", "Lots", "Symbol", "Price", "Position", "Reason", "Commission", "Swap", "Profit"],
    rows: deals.map((d) => [d.ticket, time(d.executed_at), d.entry, d.side, d.volume, d.symbol, d.price, d.position_ticket,
      d.reason, d.commission, d.swap, d.profit]),
    money: [11], amounts: [9, 10, 11],
  } : tab === "pnl" ? {
    head: [group === "day" ? "Day (UTC)" : "Symbol", "Closed trades", "Lots", "Profit", "Swap", "Commission", "Net result"],
    rows: pnlBy(deals, group === "day" ? (d) => d.executed_at.slice(0, 10) : (d) => d.symbol)
      .map((r) => [r.key, r.trades, r.lots, r.profit, r.swap, r.commission, r.net]),
    money: [3, 6], amounts: [3, 4, 5, 6],
  } : {
    head: ["Entry", "Time (UTC)", "Type", "Ledger", "Amount", "Balance after", "Description"],
    rows: ledger.map((l) => [l.entry_id, time(l.posted_at), l.entry_type, l.ledger, l.amount, l.balance_after, l.description]),
    money: [4],
    figures: [5], amounts: [4, 5],
  };
  // what is on screen and in the file are the same: in rupees when chosen, and the heading says so
  const sheet: Sheet = !inr ? source : {
    ...source,
    head: source.head.map((h, i) => (source.amounts.includes(i) ? `${h} (INR)` : h)),
    rows: source.rows.map((r) => r.map((v, i) => (source.amounts.includes(i) ? shown(String(v), currency, true)! : v))),
  };

  return (
    <section className="flex h-full flex-col bg-panel" aria-label="Reports">
      <div className="flex shrink-0 flex-wrap items-center gap-3 border-b border-line px-3">
        <h1 className="py-2 text-sm font-semibold">Reports</h1>
        <div role="tablist" className="flex">
          {TABS.map(([id, label]) => (
            <button key={id} role="tab" aria-selected={tab === id} className={`tab ${tab === id ? "tab-on" : ""}`} onClick={() => setTab(id)}>{label}</button>
          ))}
        </div>
      </div>
      <div className="flex shrink-0 flex-wrap items-center gap-2 border-b border-line px-3 py-2">
        <div role="group" aria-label="Period" className="flex flex-wrap rounded-md bg-raised p-0.5">
          {PERIODS.map(([id, label]) => (
            <button key={id} aria-pressed={period === id} onClick={() => setPeriod(id)}
              className={`rounded px-2.5 py-1 ${period === id ? "bg-accent text-white" : "text-muted hover:text-ink"}`}>{label}</button>
          ))}
        </div>
        {period === "custom" && (
          <>
            <input type="date" className="field w-auto" aria-label="From date" value={from} onChange={(e) => setFrom(e.target.value)} />
            <input type="date" className="field w-auto" aria-label="To date" value={to} onChange={(e) => setTo(e.target.value)} />
          </>
        )}
        {tab !== "ledger" && (
          <select className="field w-auto" aria-label="Symbol filter" value={symbol} onChange={(e) => setSymbol(e.target.value)}>
            <option value="">All symbols</option>
            {symbols.map((s) => <option key={s}>{s}</option>)}
          </select>
        )}
        {tab === "pnl" && (
          <select className="field w-auto" aria-label="Group by" value={group} onChange={(e) => setGroup(e.target.value as "day" | "symbol")}>
            <option value="day">By day</option><option value="symbol">By symbol</option>
          </select>
        )}
        <span className="ml-auto flex gap-2">
          <button className="btn" onClick={() => setReload((n) => n + 1)}>Refresh</button>
          <button className="btn-primary" disabled={!sheet.rows.length}
            onClick={() => download(`kt5-${tab}-${login}.csv`, toCsv(sheet.head, sheet.rows))}>Export CSV</button>
        </span>
      </div>
      {tab !== "ledger" && data && (
        <Stats label="Period totals" items={[
          ["Net result", `${cashText(t.net, currency, inr)} ${unit(currency, inr)}`, signClass(t.net)],
          ["Closed trades", String(t.trades)],
          ["Lots closed", t.lots],
          ["Winning trades", t.winRate],
          ["Gains", cashText(t.gain, currency, inr), signClass(t.gain)],
          ["Losses", cashText(t.loss, currency, inr), signClass(t.loss)],
        ]} />
      )}
      {data && !data.complete && <p className="px-3 py-1 text-warn">This period is very long: only the latest 10,000 records are included.</p>}
      <div className="min-h-0 flex-1 overflow-auto">
        <table className="w-full border-collapse" aria-label={TABS.find(([id]) => id === tab)![1]}>
          <thead><tr>{sheet.head.map((h) => <th key={h} className="th">{h}</th>)}</tr></thead>
          <tbody>
            {sheet.rows.map((r, i) => (
              <tr key={i} className="border-b border-line/50">
                {r.map((v, c) => (
                  <td key={c} className={`td ${sheet.money.includes(c) ? signClass(String(v)) : ""}`}>
                    {sheet.money.includes(c) || sheet.figures?.includes(c) ? money(String(v)) : v}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
        {!sheet.rows.length && (
          <p role="status" className={`p-4 text-center ${error ? "text-down" : "text-muted"}`}>
            {error || (login === null ? "Open a trading account first" : !range ? "Choose both dates" : !data ? "Loading…" : "Nothing in this period")}
          </p>
        )}
      </div>
    </section>
  );
}
