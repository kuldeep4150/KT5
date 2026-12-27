/* Back office: check reported USDT deposits, and set the wallet addresses clients send to. */
import { useState } from "react";
import { api, ApiError } from "../api/client";
import type { AdminDeposit, AdminWallet } from "../api/types";
import { Modal } from "../components/ui";
import { rupees } from "../lib/currency";
import { money } from "../lib/num";
import { addressInQr, readQr, sameAddress, shrink } from "../lib/qr";
import { explorerUrl, NETWORKS, shortId, validAmount, type Network } from "../lib/usdt";
import { useSession } from "../store/me";
import { useUi } from "../store/ui";
import { Card, ErrorText, Table, when, why, useLoad } from "./common";
import { MONEY_UNKNOWN, outcomeUnknown } from "./forms";

type State = "PENDING" | "APPROVED" | "REJECTED";

export default function Deposits({ writer, role }: { writer: boolean; role: string }) {
  const [state, setState] = useState<State>("PENDING");
  const list = useLoad<AdminDeposit[]>(`/api/v1/admin/deposits?state=${state}`, 10_000);
  const [review, setReview] = useState<{ d: AdminDeposit; approve: boolean } | null>(null);
  const [result, setResult] = useState("");
  const waiting = state === "PENDING";

  return (
    <div className="space-y-3">
      <Card title="USDT deposits" actions={
        <span className="flex gap-2">
          {(["PENDING", "APPROVED", "REJECTED"] as const).map((s) => (
            <button key={s} className={`btn capitalize ${state === s ? "border-accent" : ""}`} aria-pressed={state === s} onClick={() => setState(s)}>
              {s === "PENDING" ? "Waiting" : s.toLowerCase()}
            </button>
          ))}
        </span>
      }>
        <ErrorText text={list.error} />
        {result && <p role="status" className="p-1 text-up">{result}</p>}
        <Table label="Deposits" empty={list.data?.length === 0}
          head={["#", "Reported (UTC)", "Client", "Wallet ID", "Network", "Says sent", waiting ? "Check" : "Added", "Transaction", waiting ? "" : "Reason"]}>
          {list.data?.map((d) => (
            <tr key={d.id}>
              <td className="td">{d.id}</td><td className="td">{when(d.created_at)}</td>
              <td className="td">{d.email}</td><td className="td">{d.wallet ?? "—"}</td>
              <td className="td">{d.network}</td><td className="td">{money(d.amount)} USDT</td>
              <td className="td">{waiting ? (d.address_is_current ? "" : <b className="text-warn">Different address</b>) : d.credited === null ? "—" : `${rupees(d.credited)} INR`}</td>
              <td className="td"><a className="text-accent underline" href={explorerUrl(d.network, d.tx_hash)} target="_blank" rel="noreferrer">{shortId(d.tx_hash)}</a></td>
              <td className="td">
                {!waiting ? d.comment : (
                  <span className="flex justify-end gap-1">
                    <button className="btn-primary py-0" disabled={!writer || d.own} title={d.own ? "Another administrator has to check your own deposit" : ""}
                      aria-label={`Approve deposit ${d.id}`} onClick={() => setReview({ d, approve: true })}>Approve</button>
                    <button className="btn py-0" disabled={!writer || d.own} aria-label={`Reject deposit ${d.id}`} onClick={() => setReview({ d, approve: false })}>Reject</button>
                  </span>
                )}
              </td>
            </tr>
          ))}
        </Table>
      </Card>
      <Wallets role={role} />
      {review && (
        <Review key={`${review.d.id}-${review.approve}`} d={review.d} approve={review.approve}
          onClose={() => { setReview(null); list.reload(); }} onDone={(text) => { setResult(text); setReview(null); list.reload(); }} />
      )}
    </div>
  );
}

function Review({ d, approve, onClose, onDone }: { d: AdminDeposit; approve: boolean; onClose(): void; onDone(text: string): void }) {
  const [amount, setAmount] = useState(""); // typed from the explorer, never copied from the client's claim
  const [comment, setComment] = useState("");
  const [checked, setChecked] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const valid = comment.trim().length >= 3 && (!approve || (validAmount(amount) && checked));

  const run = async () => {
    setBusy(true);
    setError("");
    try {
      await api.post(`/api/v1/admin/deposits/${d.id}/${approve ? "approve" : "reject"}`,
        approve ? { amount, comment: comment.trim() } : { comment: comment.trim() });
      onDone(approve ? `Deposit ${d.id}: ₹${money(String(Number(amount) * 100))} added to ${d.email}'s main wallet` : `Deposit ${d.id} rejected`);
    } catch (e) {
      setError(e instanceof ApiError && outcomeUnknown(e.status) ? MONEY_UNKNOWN : why(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal title={`${approve ? "Approve" : "Reject"} deposit ${d.id}`} onClose={onClose} width="max-w-lg">
      <div className="space-y-3">
        <ul className="space-y-1">
          <li>Client {d.email}, main wallet {d.wallet ?? "(new)"}</li>
          <li>Says: <b>{money(d.amount)} USDT</b> on {NETWORKS[d.network]}</li>
          <li className="break-all">To address: <code>{d.address}</code></li>
          <li className="break-all"><a className="text-accent underline" href={explorerUrl(d.network, d.tx_hash)} target="_blank" rel="noreferrer">Open the transaction on the block explorer</a></li>
        </ul>
        {!d.address_is_current && <p className="text-warn">This is not the address set now. Check that it is one of your own wallets.</p>}
        {approve && (
          <>
            <label className="block"><span className="mb-1 block text-muted">Amount that really arrived (USDT)</span>
              <input className="field" inputMode="decimal" value={amount} onChange={(e) => setAmount(e.target.value.trim())} />
            </label>
            {validAmount(amount) && Number(amount) !== Number(d.amount) && <p className="text-warn">This differs from what the client reported.</p>}
            <label className="flex gap-2"><input type="checkbox" checked={checked} onChange={(e) => setChecked(e.target.checked)} />
              <span>On the explorer I saw: <b>successful</b>, the <b>official USDT token</b> (fake tokens use the same name), sent <b>to our address</b>, for this amount, and <b>not already credited</b> by hand.</span>
            </label>
          </>
        )}
        <label className="block"><span className="mb-1 block text-muted">{approve ? "Comment (audit log)" : "Reason (the client sees it)"}</span>
          <input className="field" maxLength={180} value={comment} onChange={(e) => setComment(e.target.value)} />
        </label>
        <ErrorText text={error} />
        <div className="flex justify-end gap-2">
          <button className="btn" onClick={onClose}>Cancel</button>
          <button className="btn-primary" disabled={!valid || busy} onClick={() => void run()}>
            {busy ? "Working…" : approve ? "Add the funds" : "Reject"}
          </button>
        </div>
      </div>
    </Modal>
  );
}

function Wallets({ role }: { role: string }) {
  const wallets = useLoad<AdminWallet[]>("/api/v1/admin/wallets");
  const me = useSession((s) => s.me);
  const [editing, setEditing] = useState<Network | null>(null);
  const boss = role === "SUPERADMIN";
  const may = boss && !!me?.mfa_enabled;

  return (
    <Card title="Deposit wallet addresses">
      <ErrorText text={wallets.error} />
      {!boss && <p className="p-1 text-muted">Only a super administrator can change these.</p>}
      {boss && !me?.mfa_enabled && (
        <p className="p-1 text-warn">Switch on two-step sign-in to change wallet addresses.{" "}
          <button className="btn" onClick={() => useUi.getState().openSecurity(true)}>Switch it on</button></p>
      )}
      <Table label="Wallets" head={["Network", "Address", "QR code", "Minimum", "Open", "Changed (UTC)", ""]}>
        {(Object.keys(NETWORKS) as Network[]).map((n) => {
          const w = wallets.data?.find((x) => x.network === n);
          return (
            <tr key={n}>
              <td className="td">{NETWORKS[n]}</td>
              <td className="td font-mono">{w?.address ?? "not set"}</td>
              <td className="td">{w?.qr ? <img src={w.qr} alt={`${n} QR code`} className="ml-auto h-16 w-16 bg-white object-contain" /> : "—"}</td>
              <td className="td">{w ? `${w.min_amount} USDT` : "—"}</td>
              <td className="td">{w ? (w.active ? "Yes" : "No") : "—"}</td>
              <td className="td">{w ? when(w.updated_at) : "—"}</td>
              <td className="td"><button className="btn py-0" disabled={!may} aria-label={`Change ${n} wallet`} onClick={() => setEditing(n)}>{w ? "Change" : "Set"}</button></td>
            </tr>
          );
        })}
      </Table>
      {editing && (
        <WalletForm key={editing} network={editing} current={wallets.data?.find((x) => x.network === editing)}
          onClose={() => setEditing(null)} onSaved={() => { setEditing(null); wallets.reload(); }} />
      )}
    </Card>
  );
}

function WalletForm({ network, current, onClose, onSaved }: { network: Network; current?: AdminWallet; onClose(): void; onSaved(): void }) {
  const [address, setAddress] = useState(current?.address ?? "");
  const [minimum, setMinimum] = useState(current?.min_amount ?? "10");
  const [active, setActive] = useState(current?.active ?? true);
  const [code, setCode] = useState("");
  const [checked, setChecked] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  // undefined: keep what is saved; "": remove it; otherwise the new picture
  const [qr, setQr] = useState<string | undefined>(undefined);
  const [says, setSays] = useState<string | null>(null); // what the new picture says, if the browser can read it
  const kept = qr === undefined && current?.address === address ? current.qr : null;
  const shown = qr || kept;
  const wrong = !!qr && says !== null && !sameAddress(network, addressInQr(says), address);

  const pick = async (file: File | undefined) => {
    if (!file) return;
    setError("");
    setChecked(false);
    try {
      setQr(await shrink(file));
      setSays(await readQr(file));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  };
  const valid = !wrong && address.length >= 34 && validAmount(minimum) && code.trim().length >= 6 && checked;

  const save = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!valid || busy) return;
    setBusy(true);
    setError("");
    try {
      await api.put(`/api/v1/admin/wallets/${network}`, { address, qr, min_amount: minimum, active, code: code.trim() });
      onSaved();
    } catch (err) {
      setError(why(err));
      setCode("");
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal title={`${NETWORKS[network]} wallet`} onClose={onClose} width="max-w-lg">
      <form className="space-y-3" onSubmit={save}>
        <label className="block"><span className="mb-1 block text-muted">Address clients send USDT to (paste from your wallet)</span>
          <input className="field font-mono" value={address} maxLength={64} spellCheck={false} autoComplete="off"
            onChange={(e) => { setAddress(e.target.value.trim()); setChecked(false); }} />
        </label>
        {address && <p className="break-all rounded border border-line bg-bg p-2 text-center font-mono text-sm">{address.match(/.{1,6}/g)?.join(" ")}</p>}
        <div>
          <span className="mb-1 block text-muted">QR code picture of this address (PNG or JPG)</span>
          <input type="file" accept="image/png,image/jpeg" aria-label="QR code picture" onChange={(e) => void pick(e.target.files?.[0])} />
          {shown && (
            <div className="mt-2 flex items-end gap-3">
              <img src={shown} alt="QR code preview" className="h-40 w-40 rounded border border-line bg-white object-contain p-1" />
              <button type="button" className="btn" onClick={() => { setQr(""); setSays(null); setChecked(false); }}>Remove picture</button>
            </div>
          )}
          {qr === undefined && current?.qr && current.address !== address && <p className="text-warn">The old picture belongs to the old address and will be removed.</p>}
          {wrong && <p role="alert" className="text-down">This QR code shows a different address: {addressInQr(says!)}</p>}
          {!!qr && says !== null && !wrong && <p className="text-up">The QR code matches the address.</p>}
        </div>
        <label className="block"><span className="mb-1 block text-muted">Minimum deposit (USDT)</span>
          <input className="field" inputMode="decimal" value={minimum} onChange={(e) => setMinimum(e.target.value.trim())} />
        </label>
        <label className="flex gap-2"><input type="checkbox" checked={active} onChange={(e) => setActive(e.target.checked)} /><span>Open for deposits</span></label>
        <label className="flex gap-2"><input type="checkbox" checked={checked} onChange={(e) => setChecked(e.target.checked)} />
          <span>I compared this address with my wallet, character by character, and it is a {network} address I control.
            {shown ? <b> I scanned the QR code with my phone and it shows exactly this address.</b> : null}</span>
        </label>
        <label className="block"><span className="mb-1 block text-muted">Code from your authenticator app</span>
          <input className="field" value={code} maxLength={32} autoComplete="one-time-code" onChange={(e) => setCode(e.target.value)} />
        </label>
        <ErrorText text={error} />
        <button className="btn-primary w-full py-1.5" disabled={!valid || busy}>{busy ? "Saving…" : "Save address"}</button>
      </form>
    </Modal>
  );
}
