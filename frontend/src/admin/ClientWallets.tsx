/* Back office: every client's main wallet (USD), with the history of one. */
import { useState } from "react";
import type { MainWallet } from "../api/types";
import { Modal } from "../components/ui";
import { money, signClass } from "../lib/num";
import { Card, ErrorText, Table, when, useLoad } from "./common";

interface List { total: string; wallets: { number: number; email: string; name: string; balance: string }[] }

export default function ClientWallets() {
  const [q, setQ] = useState("");
  const [open, setOpen] = useState<{ number: number; email: string } | null>(null);
  const list = useLoad<List>(`/api/v1/admin/client-wallets${q.trim() ? `?q=${encodeURIComponent(q.trim())}` : ""}`, 15_000);

  return (
    <Card title="Main wallets (USD)" actions={
      <input className="field w-56" aria-label="Search wallets" placeholder="Wallet ID, email or name" value={q} onChange={(e) => setQ(e.target.value)} />
    }>
      <ErrorText text={list.error} />
      <p className="p-1"><span className="text-muted">Held in all wallets now </span><b>{money(list.data?.total)} USD</b></p>
      <Table label="Main wallets" head={["Wallet ID", "Client", "Name", "Balance (USD)", ""]} empty={list.data?.wallets.length === 0}>
        {list.data?.wallets.map((w) => (
          <tr key={w.number} className="border-b border-line/50">
            <td className="td">{w.number}</td><td className="td">{w.email}</td><td className="td">{w.name}</td>
            <td className="td font-semibold">{money(w.balance)}</td>
            <td className="td"><button className="btn py-0" aria-label={`History of wallet ${w.number}`} onClick={() => setOpen(w)}>History</button></td>
          </tr>
        ))}
      </Table>
      {(list.data?.wallets.length ?? 0) >= 200 && <p className="p-1 text-muted">Showing the latest 200 wallets: search to find another.</p>}
      {open && <History key={open.number} number={open.number} email={open.email} onClose={() => setOpen(null)} />}
    </Card>
  );
}

function History({ number, email, onClose }: { number: number; email: string; onClose(): void }) {
  const one = useLoad<Pick<MainWallet, "number" | "balance" | "history">>(`/api/v1/admin/client-wallets/${number}`);
  return (
    <Modal title={`Wallet ${number} — ${email}`} onClose={onClose} width="max-w-3xl">
      <ErrorText text={one.error} />
      <p className="mb-2"><span className="text-muted">Balance </span><b>{money(one.data?.balance)} USD</b></p>
      <Table label="Wallet lines" head={["Entry", "Time (UTC)", "Account", "Amount (USD)", "After", "Description"]} empty={one.data?.history.length === 0}>
        {one.data?.history.map((l) => (
          <tr key={l.entry_id} className="border-b border-line/50">
            <td className="td">{l.entry_id}</td><td className="td">{when(l.at)}</td><td className="td">{l.login ?? "—"}</td>
            <td className={`td ${signClass(l.amount)}`}>{money(l.amount)}</td><td className="td">{money(l.balance_after)}</td>
            <td className="td">{l.description}</td>
          </tr>
        ))}
      </Table>
    </Modal>
  );
}
