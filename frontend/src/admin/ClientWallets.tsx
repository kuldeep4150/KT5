/* Back office: every client's main wallet (INR), with the history of one. */
import { useState } from "react";
import { api, ApiError } from "../api/client";
import type { MainWallet } from "../api/types";
import { Modal } from "../components/ui";
import { rupees } from "../lib/currency";
import { newRequestId, signClass } from "../lib/num";
import { Card, ErrorText, Table, when, useLoad } from "./common";

interface List { total: string; wallets: { number: number; email: string; name: string; balance: string; credit: string }[] }

export default function ClientWallets() {
  const [q, setQ] = useState("");
  const [open, setOpen] = useState<{ number: number; email: string } | null>(null);
  const [credit, setCredit] = useState<{ number: number; email: string; credit: string } | null>(null);
  const list = useLoad<List>(`/api/v1/admin/client-wallets${q.trim() ? `?q=${encodeURIComponent(q.trim())}` : ""}`, 15_000);

  return (
    <Card title="Main wallets (INR)" actions={
      <input className="field w-56" aria-label="Search wallets" placeholder="Wallet ID, email or name" value={q} onChange={(e) => setQ(e.target.value)} />
    }>
      <ErrorText text={list.error} />
      <p className="p-1"><span className="text-muted">Held in all wallets now </span><b>{rupees(list.data?.total)} INR</b></p>
      <Table label="Main wallets" head={["Wallet ID", "Client", "Name", "Deposit (INR)", "Credit (INR)", ""]} empty={list.data?.wallets.length === 0}>
        {list.data?.wallets.map((w) => (
          <tr key={w.number} className="border-b border-line/50">
            <td className="td">{w.number}</td><td className="td">{w.email}</td><td className="td">{w.name}</td>
            <td className="td font-semibold">{rupees(w.balance)}</td>
            <td className="td">{rupees(w.credit)}</td>
            <td className="td flex gap-1">
              <button className="btn py-0" aria-label={`History of wallet ${w.number}`} onClick={() => setOpen(w)}>History</button>
              <button className="btn py-0" aria-label={`Credit of wallet ${w.number}`} onClick={() => setCredit(w)}>Credit</button>
            </td>
          </tr>
        ))}
      </Table>
      {(list.data?.wallets.length ?? 0) >= 200 && <p className="p-1 text-muted">Showing the latest 200 wallets: search to find another.</p>}
      {credit && <CreditBox key={credit.number} wallet={credit} onClose={() => { setCredit(null); list.reload(); }} />}
      {open && <History key={open.number} number={open.number} email={open.email} onClose={() => setOpen(null)} />}
    </Card>
  );
}

function History({ number, email, onClose }: { number: number; email: string; onClose(): void }) {
  const one = useLoad<Pick<MainWallet, "number" | "balance" | "credit" | "history">>(`/api/v1/admin/client-wallets/${number}`);
  return (
    <Modal title={`Wallet ${number} — ${email}`} onClose={onClose} width="max-w-3xl">
      <ErrorText text={one.error} />
      <p className="mb-2"><span className="text-muted">Deposit </span><b>{rupees(one.data?.balance)} INR</b> <span className="text-muted"> · Credit </span><b>{rupees(one.data?.credit)} INR</b></p>
      <Table label="Wallet lines" head={["Entry", "Time (UTC)", "Account", "Amount (INR, whole rupees)", "After", "Description"]} empty={one.data?.history.length === 0}>
        {one.data?.history.map((l) => (
          <tr key={l.entry_id} className="border-b border-line/50">
            <td className="td">{l.entry_id}</td><td className="td">{when(l.at)}</td><td className="td">{l.login ?? "—"}</td>
            <td className={`td ${signClass(l.amount)}`}>{rupees(l.amount)}</td><td className="td">{rupees(l.balance_after)}</td>
            <td className="td">{l.description}</td>
          </tr>
        ))}
      </Table>
    </Modal>
  );
}

function CreditBox({ wallet, onClose }: { wallet: { number: number; email: string; credit: string }; onClose(): void }) {
  const [add, setAdd] = useState(true);
  const [amount, setAmount] = useState("");
  const [comment, setComment] = useState("");
  const [error, setError] = useState("");
  const [done, setDone] = useState("");
  const [busy, setBusy] = useState(false);
  const [rid] = useState(() => newRequestId());
  const send = async () => {
    setBusy(true); setError("");
    try {
      const r = await api.post<{ credit: string }>(`/api/v1/admin/client-wallets/${wallet.number}/credit`, { add, amount: (Number(amount) / 100).toFixed(2), comment, request_id: rid });
      setDone(`Done. Credit in the wallet is now ${rupees(r.credit)} INR.`);
    } catch (e) { setError(e instanceof ApiError ? e.message : String(e)); } finally { setBusy(false); }
  };
  return (
    <Modal title={`Credit — wallet ${wallet.number} (${wallet.email})`} onClose={onClose} width="max-w-md">
      <p className="mb-2 text-muted">Credit can be traded in any account but never withdrawn. Now in the wallet: <b>{rupees(wallet.credit)} INR</b></p>
      <div className="mb-2 flex gap-2">
        <button className={add ? "btn-primary" : "btn"} onClick={() => setAdd(true)}>Add credit</button>
        <button className={add ? "btn" : "btn-primary"} onClick={() => setAdd(false)}>Remove credit</button>
      </div>
      <input className="field mb-2 w-full" aria-label="Amount in INR" placeholder="Amount (INR, whole rupees)" inputMode="decimal" value={amount} onChange={(e) => setAmount(e.target.value)} />
      <input className="field mb-2 w-full" aria-label="Reason" placeholder="Reason (shown in the history)" value={comment} onChange={(e) => setComment(e.target.value)} />
      {error && <p className="mb-2 text-down">{error}</p>}
      {done && <p className="mb-2 text-up">{done}</p>}
      <button className="btn-primary" disabled={busy || !!done || !/^\d{1,11}$/.test(amount) || comment.trim().length < 3} onClick={() => void send()}>{add ? "Add credit" : "Remove credit"}</button>
    </Modal>
  );
}
