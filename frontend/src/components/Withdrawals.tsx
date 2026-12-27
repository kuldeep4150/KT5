/* The client's side of USDT withdrawals: ask to be paid, and see what happened. */
import { useEffect, useState } from "react";
import { api, ApiError } from "../api/client";
import type { MyWithdrawal } from "../api/types";
import { D, money, newRequestId } from "../lib/num";
import { explorerUrl, NETWORKS, shortId, validAmount, type Network } from "../lib/usdt";
import { useSession } from "../store/me";
import { Modal } from "./ui";

const why = (e: unknown) => (e instanceof ApiError ? e.message : String(e));
const time = (iso: string) => new Date(iso).toISOString().slice(0, 16).replace("T", " ");
const MINIMUM = 10;
/** What may be typed in the amount box: digits with up to two decimals. */
const isAmountText = (v: string) => /^\d{0,9}(\.\d{0,2})?$/.test(v);

export function Withdraw({ balance, onClose, onSent }: { balance: string; onClose(): void; onSent(): void }) {
  const twoStep = useSession((s) => !!s.me?.mfa_enabled);
  const email = useSession((s) => s.me?.email ?? "");
  const [network, setNetwork] = useState<Network>("TRC20");
  const [address, setAddress] = useState("");
  const [amount, setAmount] = useState("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [checked, setChecked] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false);
  // kept for a retry of the same request, new as soon as anything about it changes
  const [requestId, setRequestId] = useState(newRequestId);
  const change = (set: (v: string) => void) => (v: string) => { set(v); setRequestId(newRequestId()); setError(""); };

  const low = validAmount(amount) && Number(amount) < MINIMUM;
  const high = validAmount(amount) && D(amount).gt(balance);
  const valid = address.length >= 34 && validAmount(amount) && !low && !high && !!password
    && (!twoStep || code.trim().length >= 6) && checked;

  const send = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!valid || busy) return;
    setBusy(true);
    setError("");
    try {
      await api.post("/api/v1/withdrawals",
        { network, address, amount, password, code: twoStep ? code.trim() : undefined, request_id: requestId });
      setDone(true);
      onSent();
    } catch (err) {
      setError(why(err));
      setCode("");
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal title="Withdraw in USDT — main wallet" onClose={onClose} width="max-w-lg">
      {done ? (
        <div className="space-y-3">
          <p className="text-up">Your withdrawal request is waiting to be paid.</p>
          <p>The amount has left your main wallet. If the request is rejected, it comes back. Follow it under <b>My withdrawals</b>.</p>
          <button className="btn-primary w-full py-2" onClick={onClose}>Close</button>
        </div>
      ) : (
        <form className="space-y-3" onSubmit={send}>
          <div role="group" aria-label="Network" className="flex rounded-md bg-raised p-0.5">
            {(Object.keys(NETWORKS) as Network[]).map((n) => (
              <button key={n} type="button" aria-pressed={network === n}
                onClick={() => { setNetwork(n); change(setAddress)(""); setChecked(false); }}
                className={`flex-1 rounded px-2 py-1.5 font-semibold ${network === n ? "bg-accent text-white" : "text-muted hover:text-ink"}`}>
                {NETWORKS[n]}
              </button>
            ))}
          </div>
          <label className="block"><span className="mb-1 block text-muted">Your {network} wallet address</span>
            <input className="field font-mono" value={address} maxLength={64} spellCheck={false} autoComplete="off"
              onChange={(e) => { change(setAddress)(e.target.value.trim()); setChecked(false); }} />
          </label>
          {/* not a <label>: a click on a label would press the MAX button */}
          <div>
            <span className="mb-1 block text-muted">Amount (USDT)</span>
            <span className="flex">
              <input className="field rounded-r-none" inputMode="decimal" aria-label="Amount (USDT)" value={amount}
                name="withdraw-amount" autoComplete="off" placeholder="0"
                onChange={(e) => { const v = e.target.value.trim(); if (isAmountText(v)) change(setAmount)(v); }} />
              <button type="button" className="btn shrink-0 rounded-l-none font-semibold text-accent" disabled={D(balance).lte(0)}
                title="Use the whole main wallet balance" onClick={() => change(setAmount)(balance)}>MAX</button>
            </span>
          </div>
          <p className="text-muted">In your main wallet: <b>₹{money(D(balance).times(100).toFixed(2))}</b> (= {money(balance)} USDT, 1 USDT = ₹100) · minimum {MINIMUM} USDT. Money in a trading account returns to the wallet when you have no open trades.</p>
          {low && <p className="text-down">The minimum is {MINIMUM} USDT.</p>}
          {high && <p className="text-down">That is more than your main wallet holds.</p>}
          {validAmount(amount) && !high && <p className="text-muted">₹{money(D(amount).times(100).toFixed(2))} will be taken from your main wallet.</p>}
          {/* a saved sign-in belongs here: without this the browser puts the email in the box above the password */}
          <input className="sr-only" type="text" name="username" autoComplete="username" value={email} readOnly tabIndex={-1} aria-hidden="true" />
          <label className="block"><span className="mb-1 block text-muted">Your password</span>
            <input className="field" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />
          </label>
          {twoStep && (
            <label className="block"><span className="mb-1 block text-muted">Code from your authenticator app</span>
              <input className="field" value={code} maxLength={32} autoComplete="one-time-code" onChange={(e) => setCode(e.target.value)} />
            </label>
          )}
          <label className="flex gap-2"><input type="checkbox" checked={checked} onChange={(e) => setChecked(e.target.checked)} />
            <span>This is my own wallet on <b>{NETWORKS[network]}</b>. I checked the address; money sent to a wrong one cannot be recovered.</span>
          </label>
          {error && <p role="alert" className="text-down">{error}</p>}
          <button className="btn-primary w-full py-2" disabled={!valid || busy}>{busy ? "Sending…" : "Request withdrawal"}</button>
        </form>
      )}
    </Modal>
  );
}

const TONE = { PENDING: "text-warn", PAID: "text-up", REJECTED: "text-down" };
const LABEL = { PENDING: "Waiting", PAID: "Paid", REJECTED: "Rejected" };

export function MyWithdrawals({ version }: { version: number }) {
  const [rows, setRows] = useState<MyWithdrawal[] | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let alive = true;
    let timer: ReturnType<typeof setTimeout>;
    const run = () =>
      api.get<MyWithdrawal[]>("/api/v1/withdrawals")
        .then((r) => alive && (setRows(r), setError("")))
        .catch((e) => alive && setError(why(e)))
        .finally(() => { if (alive) timer = setTimeout(run, 10_000); });
    void run();
    return () => { alive = false; clearTimeout(timer); };
  }, [version]);

  return (
    <div className="h-full overflow-auto">
      <table className="w-full border-collapse" aria-label="My withdrawals">
        <thead><tr>{["Time (UTC)", "From", "Network", "Amount (USDT)", "Taken (INR)", "Status", "To address", "Payment", "Note"].map((h) => <th key={h} className="th">{h}</th>)}</tr></thead>
        <tbody>
          {rows?.map((w) => (
            <tr key={w.id} className="border-b border-line/50">
              <td className="td text-muted">{time(w.created_at)}</td>
              <td className="td">{w.login ?? "Main wallet"}</td>
              <td className="td">{w.network}</td>
              <td className="td">{money(w.amount)}</td>
              <td className="td">{money(D(w.amount).times(100).toFixed(2))}</td>
              <td className={`td font-semibold ${TONE[w.status]}`}>{LABEL[w.status]}</td>
              <td className="td font-mono" title={w.address}>{shortId(w.address)}</td>
              <td className="td">{w.tx_hash ? <a className="text-accent underline" href={explorerUrl(w.network, w.tx_hash)} target="_blank" rel="noreferrer">{shortId(w.tx_hash)}</a> : "—"}</td>
              <td className="td text-muted">{w.status === "REJECTED" ? w.comment : ""}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {!rows?.length && <p className={`p-4 text-center ${error ? "text-down" : "text-muted"}`}>{error || (rows ? "No withdrawals yet" : "Loading…")}</p>}
    </div>
  );
}
