/* Back office: separate money ledgers for Standard (USD) and Cent (USC) accounts. */
import { useState } from "react";
import { api } from "../api/client";
import { shown } from "../lib/currency";
import { money, signClass } from "../lib/num";
import { toCsv } from "../lib/reports";
import ClientWallets from "./ClientWallets";
import { Card, ErrorText, Table, when, why, useLoad } from "./common";

type Currency = "USD" | "USC";
const BOOKS: [Currency | "WALLET", string][] = [["USC", "Cent accounts (INR)"], ["USD", "Standard accounts (INR)"], ["WALLET", "Main wallets (INR)"]];
const TYPES = ["DEPOSIT", "WITHDRAWAL", "TRANSFER", "TRADE_PNL", "CREDIT_IN", "CREDIT_OUT", "ADJUSTMENT",
  "REVERSAL", "NEGATIVE_BALANCE_RESET"];
const PAGE = 200;
const EXPORT_PAGES = 20;

interface Line { id: number; entry_id: number; at: string; type: string; ledger: string; amount: string; login: number; email: string; description: string }
interface Page {
  currency: Currency; accounts: number; balance: string; credit: string; rows: Line[];
  totals: { type: string; ledger: string; count: number; amount: string }[];
}

const label = (t: string) => t.replace(/_/g, " ").toLowerCase().replace(/^./, (c) => c.toUpperCase());

export default function Ledgers() {
  const [view, setView] = useState<Currency | "WALLET">("USC");
  return (
    <div className="space-y-3">
      <div role="tablist" aria-label="Ledger" className="flex w-fit flex-wrap rounded-md bg-raised p-0.5">
        {BOOKS.map(([c, name]) => (
          <button key={c} role="tab" aria-selected={view === c} onClick={() => setView(c)}
            className={`rounded px-3 py-1.5 font-semibold ${view === c ? "bg-accent text-white" : "text-muted hover:text-ink"}`}>{name}</button>
        ))}
      </div>
      {/* the key starts each ledger afresh: first page, same filters cleared */}
      {view === "WALLET" ? <ClientWallets /> : <Book key={view} currency={view} />}
    </div>
  );
}

function Book({ currency }: { currency: Currency }) {
  const cash = (v: string | null | undefined) => money(shown(v, currency, true));
  const [type, setType] = useState("");
  const [q, setQ] = useState("");
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [page, setPage] = useState(0);
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);

  const query = (limit: number, offset: number) => {
    const p = new URLSearchParams({ currency, limit: String(limit), offset: String(offset) });
    if (type) p.set("entry_type", type);
    if (q.trim()) p.set("q", q.trim());
    if (start) p.set("start", start);
    if (end) p.set("end", end);
    return `/api/v1/admin/ledger?${p}`;
  };
  const book = useLoad<Page>(query(PAGE, page * PAGE), 15_000);
  const d = book.data;
  const count = d?.totals.reduce((n, t) => n + t.count, 0) ?? 0;
  const change = (set: (v: string) => void) => (v: string) => { set(v); setPage(0); };

  const exportCsv = async () => {
    setBusy(true);
    setProblem("");
    try {
      const rows: Line[] = [];
      for (let n = 0; n < EXPORT_PAGES; n++) {
        const batch = (await api.get<Page>(query(500, n * 500))).rows;
        rows.push(...batch);
        if (batch.length < 500) break;
      }
      if (rows.length >= EXPORT_PAGES * 500) setProblem("Only the latest 10,000 lines were exported: choose a shorter period.");
      const csv = toCsv(["Entry", "Time (UTC)", "Account", "Client", "Type", "Ledger", `Amount (${currency})`, "Description"],
        rows.map((r) => [r.entry_id, when(r.at), r.login, r.email, r.type, r.ledger, r.amount, r.description]));
      const url = URL.createObjectURL(new Blob(["\ufeff", csv], { type: "text/csv;charset=utf-8" }));
      const a = document.createElement("a");
      a.href = url;
      a.download = `kt5-ledger-${currency}.csv`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (e) {
      setProblem(why(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-3">
      <Card title={`${currency === "USC" ? "Cent accounts" : "Standard accounts"} totals (INR)`}>
        <div className="flex flex-wrap gap-x-6 gap-y-1 p-1">
          <span><span className="text-muted">Accounts </span><b>{d?.accounts ?? "—"}</b></span>
          <span><span className="text-muted">Balances held now </span><b>{cash(d?.balance)} INR</b></span>
          <span><span className="text-muted">Credit held now </span><b>{cash(d?.credit)} INR</b></span>
        </div>
        <Table label="Totals by type" head={["Type", "Ledger", "Entries", `Total (${currency})`]} empty={d?.totals.length === 0}>
          {d?.totals.map((t) => (
            <tr key={`${t.type}-${t.ledger}`}>
              <td className="td">{label(t.type)}</td><td className="td">{t.ledger}</td><td className="td">{t.count}</td>
              <td className={`td font-semibold ${signClass(t.amount)}`}>{cash(t.amount)}</td>
            </tr>
          ))}
        </Table>
        <p className="p-1 text-[11px] text-muted">Totals follow the filters below. Amounts are from the client's side: positive was added to the client.
          Commission charged when a trade opens and swap booked when it closes appear under Trade pnl.</p>
      </Card>

      <Card title={`${currency} ledger`} actions={
        <span className="flex flex-wrap items-center gap-2">
          <input className="field w-48" aria-label="Search" placeholder="Account, email or name" value={q} onChange={(e) => change(setQ)(e.target.value)} />
          <select className="field w-auto" aria-label="Type" value={type} onChange={(e) => change(setType)(e.target.value)}>
            <option value="">All types</option>
            {TYPES.map((t) => <option key={t} value={t}>{label(t)}</option>)}
          </select>
          <input type="date" className="field w-auto" aria-label="From date" value={start} onChange={(e) => change(setStart)(e.target.value)} />
          <input type="date" className="field w-auto" aria-label="To date" value={end} onChange={(e) => change(setEnd)(e.target.value)} />
          <button className="btn-primary" disabled={busy || !count} onClick={() => void exportCsv()}>{busy ? "Exporting…" : "Export CSV"}</button>
        </span>
      }>
        <ErrorText text={book.error || problem} />
        <Table label={`${currency} ledger lines`} head={["Entry", "Time (UTC)", "Account", "Client", "Type", "Ledger", `Amount (${currency})`, "Description"]}
          empty={d?.rows.length === 0}>
          {d?.rows.map((r) => (
            <tr key={r.id} className="border-b border-line/50">
              <td className="td">{r.entry_id}</td><td className="td">{when(r.at)}</td><td className="td">{r.login}</td><td className="td">{r.email}</td>
              <td className="td">{label(r.type)}</td><td className="td">{r.ledger}</td>
              <td className={`td ${signClass(r.amount)}`}>{cash(r.amount)}</td><td className="td">{r.description}</td>
            </tr>
          ))}
        </Table>
        <div className="flex items-center justify-end gap-2 p-1">
          <span className="text-muted">{count ? `${page * PAGE + 1}–${page * PAGE + (d?.rows.length ?? 0)} of ${count}` : ""}</span>
          <button className="btn" disabled={page === 0} onClick={() => setPage(page - 1)}>Newer</button>
          <button className="btn" disabled={(page + 1) * PAGE >= count} onClick={() => setPage(page + 1)}>Older</button>
        </div>
      </Card>
    </div>
  );
}
