/* The first screen for a signed-in client who has no trading account yet. */
import { useState } from "react";
import { api } from "../api/client";
import { isStaff } from "../admin/forms";
import { useSession } from "../store/me";
import { useUi } from "../store/ui";
import { useTrading } from "../store/trading";
import Logo from "./Logo";

export default function OpenAccount() {
  const openAccount = useTrading((s) => s.openAccount);
  const error = useTrading((s) => s.accountError);
  const role = useSession((s) => s.me?.role);
  const [busy, setBusy] = useState(false);

  const open = async () => {
    setBusy(true);
    await openAccount("STANDARD");
    setBusy(false);
  };

  return (
    <div className="flex h-full min-h-screen flex-col items-center overflow-y-auto bg-bg px-4 py-8 text-ink">
      <Logo height={32} />
      <h1 className="mt-6 text-center text-xl font-semibold">Open your trading account</h1>
      <p className="mt-2 max-w-md text-center text-sm text-muted">
        You need a trading account before you can trade. Your money stays in your main wallet
        and is used in your account when you open a trade.
      </p>
      <section className="mt-6 flex w-full max-w-sm flex-col rounded-xl border border-line bg-panel p-4">
        <h2 className="font-semibold">Standard account</h2>
        <p className="mt-1 flex-1 text-sm text-muted">Your balance is in Indian rupees (INR). You add funds in USDT at 1 USDT = ₹100.</p>
        <button className="btn-primary mt-4" disabled={busy} onClick={() => void open()}>
          {busy ? "Opening..." : "Open my account"}
        </button>
      </section>
      {error && <p role="alert" className="mt-4 max-w-md rounded border border-down/40 bg-down/10 px-3 py-2 text-sm text-down">{error}</p>}
      {isStaff(role) && (
        <button className="btn mt-4" onClick={() => useUi.getState().setView("admin")}>Open the back office</button>
      )}
      <button className="mt-6 text-xs text-muted underline" onClick={() => void api.logout()}>Sign out</button>
    </div>
  );
}
