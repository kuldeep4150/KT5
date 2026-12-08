/* The main wallet: its card, the transfer window and its history. */
import { useEffect, useState } from "react";
import { api, ApiError } from "../api/client";
import type { MainWallet, TransferResult } from "../api/types";
import { cashText, unit } from "../lib/currency";
import { D, money, newRequestId, signClass } from "../lib/num";
import { validAmount } from "../lib/usdt";
import { movableUsd } from "../lib/wallet";
import { useCurrency } from "../store/currency";
import { journal } from "../store/journal";
import { useTrading } from "../store/trading";
import { Modal } from "./ui";

const why = (e: unknown) => (e instanceof ApiError ? e.message : String(e));
const time = (iso: string) => new Date(iso).toISOString().slice(0, 16).replace("T", " ");

/** The signed-in user's wallet, refreshed every few seconds and whenever `version` changes. */
export function useWallet(version: number) {
  const [wallet, setWallet] = useState<MainWallet | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let alive = true;
    let timer: ReturnType<typeof setTimeout>;
    const run = () =>
      api.get<MainWallet>("/api/v1/wallet")
        .then((w) => alive && (setWallet(w), setError("")))
        .catch((e) => alive && setError(why(e)))
        .finally(() => { if (alive) timer = setTimeout(run, 10_000); });
    void run();
    return () => { alive = false; clearTimeout(timer); };
  }, [version]);
  return { wallet, error };
}

/** The tradable fund: the wallet (deposit + credit) plus what sits in the active account, in the account's currency. */
export function useFund() {
  const state = useTrading((s) => s.state);
  const { wallet } = useWallet(Number(state?.balance ?? 0) + Number(state?.credit ?? 0));
  if (!state || !wallet) return { total: undefined, equity: undefined, free: undefined };
  const extra = D(wallet.available).times(state.currency === "USC" ? 100 : 1);
  return {
    total: D(state.balance).plus(state.credit).plus(extra).toFixed(2),
    equity: D(state.equity).plus(extra).toFixed(2),
    free: D(state.free_margin).plus(extra).toFixed(2),
  };
}

export function WalletCard({ wallet, error, onAdd, onWithdraw }: {
  wallet: MainWallet | null; error: string; onAdd(): void; onWithdraw(): void;
}) {
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(String(wallet!.number));
      setCopied(true);
    } catch {
      setCopied(false); // the number can still be selected by hand
    }
  };
  return (
    <section aria-label="Main wallet" className="m-3 mb-0 flex shrink-0 flex-wrap items-center gap-x-8 gap-y-3 rounded-lg border border-accent/50 bg-panel p-3 max-md:m-1.5 max-md:mb-0 max-md:gap-x-3 max-md:gap-y-1.5 max-md:p-2">
      <div>
        <div className="text-muted">Main wallet ID</div>
        <div className="flex items-center gap-2">
          <b className="select-all text-base" data-testid="wallet-id">{wallet?.number ?? "—"}</b>
          <button className="btn py-0" disabled={!wallet} onClick={() => void copy()}>{copied ? "Copied" : "Copy"}</button>
        </div>
      </div>
      <div>
        <div className="text-muted max-md:text-[11px]">Available fund <span className="max-md:hidden">(any account you trade in uses it)</span></div>
        <b className="text-xl max-md:text-lg" data-testid="wallet-balance">{wallet ? money(wallet.available) : "—"} <span className="text-sm text-muted">USD</span></b>
        {wallet && <div className="text-muted max-md:text-[11px]">Deposit {money(wallet.balance)} + Credit {money(wallet.credit)}<span className="max-md:hidden"> (credit can be traded, not withdrawn)</span></div>}
      </div>
      {error && <span className="text-down">{error}</span>}
      <div className="ml-auto flex flex-wrap gap-2 max-md:w-full max-md:gap-1.5 [&>button]:max-md:flex-1 [&>button]:max-md:py-1.5 [&>button]:max-md:text-[12px]">
        <button className="btn-primary" onClick={onAdd}>Add funds (USDT)</button>
        <button className="btn" disabled={!wallet} onClick={onWithdraw}>Withdraw (USDT)</button>
      </div>
    </section>
  );
}

export function Transfer({ balance, onClose, onDone }: { balance: string; onClose(): void; onDone(): void }) {
  const accounts = useTrading((s) => s.accounts);
  const current = useTrading((s) => s.login);
  const state = useTrading((s) => s.state);
  const inr = useCurrency((s) => s.inr);
  const [toAccount, setToAccount] = useState(true);
  const [login, setLogin] = useState(current ?? accounts[0]?.login ?? null);
  const [amount, setAmount] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState("");
  // kept for a retry of the same transfer, new as soon as anything about it changes
  const [requestId, setRequestId] = useState(newRequestId);
  const fresh = () => { setRequestId(newRequestId()); setError(""); };

  useEffect(() => { void useTrading.getState().loadAccounts().catch(() => undefined); }, []);

  const account = accounts.find((a) => a.login === login);
  const cent = account?.account_type === "CENT";
  // free margin is known only for the account in use; the server checks every transfer
  const live = state && state.login === login ? state : null;
  const available = toAccount ? balance
    : account ? movableUsd(live?.balance ?? account.balance, live?.free_margin, cent) : "0.00";
  const high = validAmount(amount) && D(amount).gt(available);
  const valid = !!account && validAmount(amount) && D(amount).gt(0) && !high;

  const send = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!valid || busy) return;
    setBusy(true);
    setError("");
    try {
      await api.post<TransferResult>("/api/v1/wallet/transfer",
        { direction: toAccount ? "TO_ACCOUNT" : "TO_WALLET", login, amount, request_id: requestId });
      const text = `${money(amount)} USD moved ${toAccount ? `to account ${login}` : `from account ${login} to your main wallet`}`;
      journal("ok", "Account", text);
      setDone(text);
      onDone();
      await Promise.all([useTrading.getState().loadAccounts(), useTrading.getState().refresh()]);
    } catch (err) {
      // an unclear outcome keeps the same request id, so pressing again cannot move the money twice
      setError(why(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal title="Transfer" onClose={onClose}>
      {done ? (
        <div className="space-y-3">
          <p className="text-up">{done}.</p>
          <button className="btn-primary w-full py-2" onClick={onClose}>Close</button>
        </div>
      ) : !accounts.length ? (
        <p className="text-muted">Open a Standard or Cent account first, in Profile.</p>
      ) : (
        <form className="space-y-3" onSubmit={send}>
          <div role="group" aria-label="Direction" className="flex rounded-md bg-raised p-0.5">
            {([[true, "Wallet → Account"], [false, "Account → Wallet"]] as const).map(([to, label]) => (
              <button key={label} type="button" aria-pressed={to === toAccount}
                onClick={() => { setToAccount(to); setAmount(""); fresh(); }}
                className={`flex-1 rounded px-2 py-1.5 font-semibold ${to === toAccount ? "bg-accent text-white" : "text-muted hover:text-ink"}`}>
                {label}
              </button>
            ))}
          </div>
          <label className="block"><span className="mb-1 block text-muted">{toAccount ? "To account" : "From account"}</span>
            <select className="field" value={login ?? ""} onChange={(e) => { setLogin(Number(e.target.value)); setAmount(""); fresh(); }}>
              {accounts.map((a) => (
                <option key={a.login} value={a.login}>
                  {a.login} · {a.account_type === "CENT" ? "Cent" : "Standard"} · {cashText(a.balance, a.currency, inr)} {unit(a.currency, inr)}
                </option>
              ))}
            </select>
          </label>
          <div>
            <label className="block"><span className="mb-1 block text-muted">Amount (USD)</span>
              <input className="field" inputMode="decimal" value={amount} onChange={(e) => { setAmount(e.target.value.trim()); fresh(); }} />
            </label>
            <div className="mt-1 flex items-center justify-between gap-2 text-muted">
              <span>Available: <b>{money(available)} USD</b></span>
              <button type="button" className="btn py-0" disabled={D(available).lte(0)} onClick={() => { setAmount(available); fresh(); }}>All</button>
            </div>
          </div>
          {(cent || inr) && validAmount(amount) && (
            <p className="text-muted">{toAccount ? "The account receives" : "The account gives"} <b>{money(D(amount).times(100).toFixed(2))} {inr ? "INR" : "USC"}</b> ({inr ? "1 USD = 100 INR" : "100 USC = 1 USD"}).</p>
          )}
          {high && <p className="text-down">That is more than is available.</p>}
          {error && <p role="alert" className="text-down">{error}</p>}
          <button className="btn-primary w-full py-2" disabled={!valid || busy}>{busy ? "Moving…" : "Transfer"}</button>
        </form>
      )}
    </Modal>
  );
}

const KIND: Record<string, string> = { DEPOSIT: "Deposit", WITHDRAWAL: "Withdrawal", TRANSFER: "Transfer", REVERSAL: "Returned" };

export function WalletHistory({ wallet, error }: { wallet: MainWallet | null; error: string }) {
  return (
    <div className="h-full overflow-auto">
      <table className="w-full border-collapse" aria-label="Wallet history">
        <thead><tr>{["Time (UTC)", "Type", "Amount (USD)", "Wallet after", "Details"].map((h) => <th key={h} className="th">{h}</th>)}</tr></thead>
        <tbody>
          {wallet?.history.map((l) => (
            <tr key={l.entry_id} className="border-b border-line/50">
              <td className="td text-muted">{time(l.at)}</td>
              <td className="td">{KIND[l.type] ?? l.type}</td>
              <td className={`td font-semibold ${signClass(l.amount)}`}>{money(l.amount)}</td>
              <td className="td">{money(l.balance_after)}</td>
              <td className="td text-muted">{l.description}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {!wallet?.history.length && <p className={`p-4 text-center ${error ? "text-down" : "text-muted"}`}>{error || (wallet ? "No wallet movements yet" : "Loading…")}</p>}
    </div>
  );
}
