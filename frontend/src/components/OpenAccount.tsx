/* The first screen for a signed-in client who has no trading account yet. */
import { useState } from "react";
import { api } from "../api/client";
import { isStaff } from "../admin/forms";
import { useSession } from "../store/me";
import { useUi } from "../store/ui";
import { useTrading } from "../store/trading";
import Logo from "./Logo";

const KINDS = [
  { type: "STANDARD", title: "Standard account", unit: "USD",
    text: "Your balance is in US dollars. The usual choice for trading normal lot sizes." },
  { type: "CENT", title: "Cent account", unit: "USC",
    text: "Your balance is in cents: 100 USC = 1 USD. Trade very small sizes while you learn." },
] as const;

export default function OpenAccount() {
  const openAccount = useTrading((s) => s.openAccount);
  const error = useTrading((s) => s.accountError);
  const role = useSession((s) => s.me?.role);
  const [busy, setBusy] = useState<string | null>(null);

  const open = async (type: "STANDARD" | "CENT") => {
    setBusy(type);
    await openAccount(type);
    setBusy(null);
  };

  return (
    <div className="flex h-full min-h-screen flex-col items-center overflow-y-auto bg-bg px-4 py-8 text-ink">
      <Logo height={32} />
      <h1 className="mt-6 text-center text-xl font-semibold">Open your trading account</h1>
      <p className="mt-2 max-w-md text-center text-sm text-muted">
        You need a trading account before you can trade. Pick one below. Your money stays in your main wallet
        and is used in any account when you open a trade. You can open the other kind later from Profile.
      </p>
      <div className="mt-6 grid w-full max-w-2xl gap-3 sm:grid-cols-2">
        {KINDS.map((k) => (
          <section key={k.type} className="flex flex-col rounded-xl border border-line bg-panel p-4">
            <h2 className="font-semibold">{k.title}</h2>
            <p className="mt-1 flex-1 text-sm text-muted">{k.text}</p>
            <button className="btn-primary mt-4" disabled={busy !== null} onClick={() => void open(k.type)}>
              {busy === k.type ? "Opening..." : `Open ${k.title.toLowerCase()} (${k.unit})`}
            </button>
          </section>
        ))}
      </div>
      {error && <p role="alert" className="mt-4 max-w-md rounded border border-down/40 bg-down/10 px-3 py-2 text-sm text-down">{error}</p>}
      {isStaff(role) && (
        <button className="btn mt-4" onClick={() => useUi.getState().setView("admin")}>Open the back office</button>
      )}
      <button className="mt-6 text-xs text-muted underline" onClick={() => void api.logout()}>Sign out</button>
    </div>
  );
}
