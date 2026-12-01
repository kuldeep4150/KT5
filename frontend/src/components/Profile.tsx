/* The signed-in user: details, accounts, preferences and security. */
import { useState } from "react";
import { api } from "../api/client";
import { cashText, unit } from "../lib/currency";
import { useSession } from "../store/me";
import { KINDS, usePrefs, validLots, type Kind, type StartPage } from "../store/prefs";
import { ACCENTS, useTheme } from "../store/theme";
import { useTrading } from "../store/trading";
import { useCurrency } from "../store/currency";
import { useUi } from "../store/ui";

const SWATCH = { blue: "bg-[#1f68dc]", indigo: "bg-[#4f46e5]", teal: "bg-[#0c7a70]", purple: "bg-[#7e3acd]" };

function Card({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="rounded-lg border border-line bg-panel p-4">
      <h2 className="mb-3 text-sm font-semibold">{title}</h2>
      {children}
    </div>
  );
}

export default function Profile() {
  const me = useSession((s) => s.me);
  const { accounts, login, openAccount } = useTrading();
  const inr = useCurrency((s) => s.inr);
  const rows: [string, string | undefined][] = [
    ["Name", me?.full_name], ["Email", me?.email], ["Mobile", me?.phone ?? undefined], ["Role", me?.role], ["Member since", me?.created_at?.slice(0, 10)],
  ];

  return (
    <section className="h-full overflow-auto bg-bg p-3" aria-label="Profile">
      <div className="grid max-w-5xl gap-3 lg:grid-cols-2">
        <Card title="Your details">
          <dl className="space-y-1.5">
            {rows.map(([k, v]) => (
              <div key={k} className="flex justify-between gap-3"><dt className="text-muted">{k}</dt><dd className="truncate">{v ?? "—"}</dd></div>
            ))}
          </dl>
        </Card>

        <Card title="Trading accounts">
          <ul className="space-y-1.5">
            {accounts.map((a) => (
              <li key={a.login} className="flex flex-wrap justify-between gap-2">
                <span>{a.login} · {a.account_type === "CENT" ? "Cent" : "Standard"} · 1:{a.leverage}
                  {a.login === login && <span className="ml-1 rounded bg-accent/15 px-1 text-[10px] text-accent">in use</span>}</span>
                <b>{cashText(a.balance, a.currency, inr)} {unit(a.currency, inr)}</b>
              </li>
            ))}
            {!accounts.length && <li className="text-muted">No account yet</li>}
          </ul>
          <div className="mt-3 flex gap-2">
            {(["STANDARD", "CENT"] as const).filter((t) => !accounts.some((a) => a.account_type === t)).map((t) => (
              <button key={t} className="btn" onClick={() => openAccount(t)}>Open {t === "CENT" ? "Cent" : "Standard"} account</button>
            ))}
          </div>
        </Card>

        <Preferences />

        <Card title="Appearance">
          <Appearance />
        </Card>

        <Card title="Security">
          <p className="mb-2">Two-step sign-in is <b className={me?.mfa_enabled ? "text-up" : "text-warn"}>{me?.mfa_enabled ? "on" : "off"}</b>.</p>
          <div className="flex gap-2">
            <button className="btn" onClick={() => useUi.getState().openSecurity(true)}>
              {me?.mfa_enabled ? "Manage two-step sign-in" : "Switch on two-step sign-in"}
            </button>
            <button className="btn" onClick={() => void api.logout()}>Sign out</button>
          </div>
        </Card>
      </div>
    </section>
  );
}

function Preferences() {
  const { kind, lots, start, save } = usePrefs();
  const [draft, setDraft] = useState(lots);
  const ok = validLots(draft);
  return (
    <Card title="Trading preferences">
      <div className="grid gap-3 sm:grid-cols-3">
        <label><span className="mb-1 block text-muted">Default order type</span>
          <select className="field" value={kind} onChange={(e) => save({ kind: e.target.value as Kind })}>
            {KINDS.map((k) => <option key={k} value={k}>{k[0] + k.slice(1).toLowerCase()}</option>)}
          </select>
        </label>
        <label><span className="mb-1 block text-muted">Default lot size</span>
          <input className={`field ${ok ? "" : "border-down"}`} inputMode="decimal" value={draft}
            onChange={(e) => {
              const v = e.target.value.replace(",", ".");
              setDraft(v);
              // saved and put in use at once, but only while it is a sensible number
              if (validLots(v)) { save({ lots: v }); useUi.getState().setLots(v); }
            }} />
        </label>
        <label><span className="mb-1 block text-muted">Screen after sign-in</span>
          <select className="field" value={start} onChange={(e) => save({ start: e.target.value as StartPage })}>
            <option value="dashboard">Dashboard</option><option value="trade">Trade</option>
          </select>
        </label>
      </div>
      {!ok && <p className="mt-2 text-down">Enter a lot size above 0.</p>}
      <p className="mt-2 text-[11px] text-muted">Saved in this browser. A price is never filled in for you.</p>
    </Card>
  );
}

function Appearance() {
  const { mode, accent, set } = useTheme();
  return (
    <div className="space-y-3">
      <div role="group" aria-label="Theme" className="flex w-52 rounded-md bg-raised p-0.5">
        {(["light", "dark"] as const).map((m) => (
          <button key={m} aria-pressed={mode === m} onClick={() => set({ mode: m })}
            className={`flex-1 rounded px-3 py-1 capitalize ${mode === m ? "bg-accent text-white" : "text-muted hover:text-ink"}`}>{m}</button>
        ))}
      </div>
      <div role="group" aria-label="Highlight colour" className="flex gap-2">
        {ACCENTS.map((a) => (
          <button key={a} aria-label={`${a} colour`} aria-pressed={accent === a} title={a} onClick={() => set({ accent: a })}
            className={`h-6 w-6 rounded-full ${SWATCH[a]} ${accent === a ? "ring-2 ring-ink ring-offset-2 ring-offset-panel" : ""}`} />
        ))}
      </div>
    </div>
  );
}
