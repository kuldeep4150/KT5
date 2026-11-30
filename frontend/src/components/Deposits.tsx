/* The client's side of USDT deposits: where to send, report what was sent, see what happened. */
import { useEffect, useState } from "react";
import { api, ApiError } from "../api/client";
import type { MyDeposit, WalletInfo } from "../api/types";
import { money } from "../lib/num";
import { explorerUrl, NETWORKS, shortId, txProblem, validAmount, type Network } from "../lib/usdt";
import { useTrading } from "../store/trading";
import { Modal } from "./ui";

const why = (e: unknown) => (e instanceof ApiError ? e.message : String(e));
const time = (iso: string) => new Date(iso).toISOString().slice(0, 16).replace("T", " ");

export function AddFunds({ onClose, onSent }: { onClose(): void; onSent(): void }) {
  const login = useTrading((s) => s.login);
  const cent = useTrading((s) => s.accounts.find((a) => a.login === s.login)?.account_type === "CENT");
  const [wallets, setWallets] = useState<WalletInfo[] | null>(null);
  const [chosen, setChosen] = useState<Network>("TRC20");
  const [amount, setAmount] = useState("");
  const [tx, setTx] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false);
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    let alive = true;
    api.get<WalletInfo[]>("/api/v1/deposits/wallets")
      // start on a network that is open
      .then((w) => { if (!alive) return; setWallets(w); if (w.length) setChosen(w[0].network); })
      .catch((e) => alive && setError(why(e)));
    return () => { alive = false; };
  }, []);

  const w = wallets?.find((x) => x.network === chosen);
  const problem = w ? txProblem(w.network, tx) : "";
  const low = w && validAmount(amount) && Number(amount) < Number(w.min_amount);
  const valid = !!w && login !== null && validAmount(amount) && !low && !!tx.trim() && !problem;

  const send = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!valid || busy) return;
    setBusy(true);
    setError("");
    try {
      await api.post(`/api/v1/accounts/${login}/deposits`,
        { network: w.network, address: w.address, amount, tx_hash: tx.trim() });
      setDone(true);
      onSent();
    } catch (err) {
      setError(why(err));
    } finally {
      setBusy(false);
    }
  };

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(w!.address);
      setCopied(true);
    } catch {
      setCopied(false); // the address can still be selected by hand
    }
  };

  return (
    <Modal title={`Add funds in USDT — account ${login ?? ""}`} onClose={onClose} width="max-w-lg">
      {done ? (
        <div className="space-y-3">
          <p className="text-up">Your deposit is waiting to be checked.</p>
          <p>Funds appear in your account after our team confirms the transaction on the blockchain. You can follow it under <b>My deposits</b>.</p>
          <button className="btn-primary w-full py-2" onClick={onClose}>Close</button>
        </div>
      ) : !wallets ? (
        <p className={error ? "text-down" : "text-muted"}>{error || "Loading…"}</p>
      ) : (
        <form className="space-y-3" onSubmit={send}>
          {/* both networks are always offered, so it is clear when one has no address yet */}
          <div role="group" aria-label="Network" className="flex rounded-md bg-raised p-0.5">
            {(Object.keys(NETWORKS) as Network[]).map((n) => (
              <button key={n} type="button" aria-pressed={n === chosen}
                onClick={() => { setChosen(n); setTx(""); setCopied(false); setError(""); }}
                className={`flex-1 rounded px-2 py-1.5 font-semibold ${n === chosen ? "bg-accent text-white" : "text-muted hover:text-ink"}`}>
                {NETWORKS[n]}
              </button>
            ))}
          </div>
          {!w ? (
            <p className="rounded border border-line bg-bg p-3 text-muted">
              Deposits on <b>{NETWORKS[chosen]}</b> are not open yet. Please contact your administrator.
            </p>
          ) : (
            <>
              <div className="rounded border border-line bg-bg p-2">
                <div className="mb-1 text-muted">1. Send USDT to this address{w.qr ? " (scan the code or copy it)" : ""}</div>
            {/* always on white, so a phone can read it in the dark theme too */}
            {w.qr && <img src={w.qr} alt={`QR code of the ${w.network} deposit address`} className="mx-auto mb-2 h-44 w-44 rounded bg-white object-contain p-1" />}
                <div className="flex items-center gap-2">
                  <code className="min-w-0 flex-1 select-all break-all text-sm" aria-label="Deposit address">{w.address}</code>
                  <button type="button" className="btn shrink-0" onClick={() => void copy()}>{copied ? "Copied" : "Copy"}</button>
                </div>
              </div>
              <p className="rounded border border-warn bg-warn/10 p-2">
                Send <b>only USDT</b> on <b>{NETWORKS[w.network]}</b>. Another coin or network can be lost for good.
                Check the first and last characters of the address in your wallet before sending. Minimum {w.min_amount} USDT.
              </p>

              <div className="text-muted">2. After sending, tell us about it</div>
              <label className="block"><span className="mb-1 block text-muted">Amount sent (USDT)</span>
                <input className="field" inputMode="decimal" value={amount} onChange={(e) => setAmount(e.target.value.trim())} />
              </label>
              {low && <p className="text-down">The minimum is {w.min_amount} USDT.</p>}
              <label className="block"><span className="mb-1 block text-muted">Transaction ID (hash) from your wallet</span>
                <input className="field font-mono" value={tx} maxLength={70} spellCheck={false} autoComplete="off" onChange={(e) => setTx(e.target.value.trim())} />
              </label>
              {problem && <p className="text-down">{problem}</p>}
              <p className="text-muted">1 USDT is added as 1 USD{cent ? " (100 USC on this Cent account)" : ""}.</p>
              {error && <p role="alert" className="text-down">{error}</p>}
              <button className="btn-primary w-full py-2" disabled={!valid || busy}>{busy ? "Sending…" : "I have sent it"}</button>
            </>
          )}
        </form>
      )}
    </Modal>
  );
}

const TONE = { PENDING: "text-warn", APPROVED: "text-up", REJECTED: "text-down" };
const LABEL = { PENDING: "Waiting", APPROVED: "Added", REJECTED: "Rejected" };

export function MyDeposits({ version }: { version: number }) {
  const [rows, setRows] = useState<MyDeposit[] | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let alive = true;
    let timer: ReturnType<typeof setTimeout>;
    const run = () =>
      api.get<MyDeposit[]>("/api/v1/deposits")
        .then((r) => alive && (setRows(r), setError("")))
        .catch((e) => alive && setError(why(e)))
        .finally(() => { if (alive) timer = setTimeout(run, 10_000); });
    void run();
    return () => { alive = false; clearTimeout(timer); };
  }, [version]);

  return (
    <div className="h-full overflow-auto">
      <table className="w-full border-collapse" aria-label="My deposits">
        <thead><tr>{["Time (UTC)", "Account", "Network", "Sent (USDT)", "Added (USD)", "Status", "Transaction", "Note"].map((h) => <th key={h} className="th">{h}</th>)}</tr></thead>
        <tbody>
          {rows?.map((d) => (
            <tr key={d.id} className="border-b border-line/50">
              <td className="td text-muted">{time(d.created_at)}</td>
              <td className="td">{d.login}</td>
              <td className="td">{d.network}</td>
              <td className="td">{money(d.amount)}</td>
              <td className="td">{d.credited === null ? "—" : money(d.credited)}</td>
              <td className={`td font-semibold ${TONE[d.status]}`}>{LABEL[d.status]}</td>
              <td className="td"><a className="text-accent underline" href={explorerUrl(d.network, d.tx_hash)} target="_blank" rel="noreferrer">{shortId(d.tx_hash)}</a></td>
              <td className="td text-muted">{d.status === "REJECTED" ? d.comment : ""}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {!rows?.length && <p className={`p-4 text-center ${error ? "text-down" : "text-muted"}`}>{error || (rows ? "No deposits yet" : "Loading…")}</p>}
    </div>
  );
}
