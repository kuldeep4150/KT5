/* The client's side of USDT withdrawals: ask to be paid, and see what happened. */
import { useEffect, useState } from "react";
import { api, ApiError } from "../api/client";
import type { MyWithdrawal } from "../api/types";
import { D, money, newRequestId } from "../lib/num";
import { explorerUrl, NETWORKS, shortId, validAmount, type Network } from "../lib/usdt";
import { useSession } from "../store/me";
import { useTrading } from "../store/trading";
import { Modal } from "./ui";

const why = (e: unknown) => (e instanceof ApiError ? e.message : String(e));
const time = (iso: string) => new Date(iso).toISOString().slice(0, 16).replace("T", " ");
const MINIMUM = 10;

export function Withdraw({ onClose, onSent }: { onClose(): void; onSent(): void }) {
  const login = useTrading((s) => s.login);
  const state = useTrading((s) => s.state);
  const cent = useTrading((s) => s.accounts.find((a) => a.login === s.login)?.account_type === "CENT");
  const twoStep = useSession((s) => !!s.me?.mfa_enabled);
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

  // free money in USDT: never credit, never margin in use (the server decides finally)
  let free: string | null = null;
  if (state) {
    const own = D(state.free_margin).lt(state.balance) ? D(state.free_margin) : D(state.balance);
    free = (own.lt(0) ? D(0) : cent ? own.div(100) : own).toFixed(2, 1);
  }
  const low = validAmount(amount) && Number(amount) < MINIMUM;
  const high = free !== null && validAmount(amount) && D(amount).gt(free);
  const valid = login !== null && address.length >= 34 && validAmount(amount) && !low && !high && !!password
    && (!twoStep || code.trim().length >= 6) && checked;

  const send = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!valid || busy) return;
    setBusy(true);
    setError("");
    try {
      await api.post(`/api/v1/accounts/${login}/withdrawals`,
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
    <Modal title={`Withdraw in USDT — account ${login ?? ""}`} onClose={onClose} width="max-w-lg">
      {done ? (
        <div className="space-y-3">
          <p className="text-up">Your withdrawal request is waiting to be paid.</p>
          <p>The amount has left your account balance. If the request is rejected, it comes back. Follow it under <b>My withdrawals</b>.</p>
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
          <label className="block"><span className="mb-1 block text-muted">Amount (USDT)</span>
            <input className="field" inputMode="decimal" value={amount} onChange={(e) => change(setAmount)(e.target.value.trim())} />
          </label>
          <p className="text-muted">Available: <b>{free === null ? "—" : money(free)} USDT</b> · minimum {MINIMUM} USDT{cent ? " · 100 USC = 1 USDT" : ""}</p>
          {low && <p className="text-down">The minimum is {MINIMUM} USDT.</p>}
          {high && <p className="text-down">That is more than is available.</p>}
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
        <thead><tr>{["Time (UTC)", "Account", "Network", "Amount (USDT)", "Status", "To address", "Payment", "Note"].map((h) => <th key={h} className="th">{h}</th>)}</tr></thead>
        <tbody>
          {rows?.map((w) => (
            <tr key={w.id} className="border-b border-line/50">
              <td className="td text-muted">{time(w.created_at)}</td>
              <td className="td">{w.login}</td>
              <td className="td">{w.network}</td>
              <td className="td">{money(w.amount)}</td>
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
