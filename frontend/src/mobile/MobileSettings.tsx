/* Settings screen: accounts, new account, display currency, look, security and sign-out. */
import { isStaff } from "../admin/forms";
import Logo from "../components/Logo";
import { api } from "../api/client";
import { unit } from "../lib/currency";
import { initials } from "../lib/name";
import { useCash, useCurrency } from "../store/currency";
import { useSession } from "../store/me";
import { ACCENTS, useTheme } from "../store/theme";
import { useTrading } from "../store/trading";
import { useUi } from "../store/ui";
import { useMobile } from "./nav";
import { ConfirmButton } from "./parts";

const Section = ({ title, children }: { title: string; children: React.ReactNode }) => (
  <section className="space-y-2" aria-label={title}>
    <h2 className="text-[13px] font-semibold uppercase tracking-wide text-muted">{title}</h2>
    {children}
  </section>
);
const Card = ({ children }: { children: React.ReactNode }) => <div className="space-y-3 rounded-xl border border-line bg-panel p-3">{children}</div>;

export default function MobileSettings() {
  const me = useSession((s) => s.me);
  const { accounts, login, switchAccount, openAccount } = useTrading();
  const cash = useCash();
  const setInr = useCurrency((s) => s.setInr);
  const { mode, accent, set } = useTheme();
  const account = accounts.find((a) => a.login === login);

  return (
    <div className="h-full space-y-4 overflow-auto bg-bg p-3">
      <div className="flex justify-center pt-1"><Logo height={48} className="px-4" /></div>
      <div className="flex items-center gap-3 rounded-xl border border-line bg-panel p-3">
        <span className="flex h-12 w-12 shrink-0 items-center justify-center rounded-full bg-accent text-base font-bold text-white">{initials(me?.full_name)}</span>
        <div className="min-w-0">
          <div className="truncate text-[16px] font-bold">{me?.full_name ?? "—"}</div>
          <div className="truncate text-muted">{me?.email}</div>
        </div>
      </div>

      <Section title="Trading account">
        <Card>
          <select className="field py-2.5" aria-label="Active account" value={login ?? ""} onChange={(e) => switchAccount(Number(e.target.value))}>
            {accounts.length === 0 && <option value="">No account</option>}
            {accounts.map((a) => (
              <option key={a.login} value={a.login}>
                {a.login} · {a.account_type === "CENT" ? "Cent" : "Standard"} · {unit(a.currency, cash.inr)} · 1:{a.leverage}
              </option>
            ))}
          </select>
          {account && <p className="text-muted">Group {account.group} · leverage 1:{account.leverage} · {account.trade_allowed ? "trading allowed" : "trading disabled"}</p>}
          <div className="flex gap-2">
            <ConfirmButton label="New Standard account" armed="Tap again to open" onConfirm={() => void openAccount("STANDARD")} />
            <ConfirmButton label="New Cent account" armed="Tap again to open" onConfirm={() => void openAccount("CENT")} />
          </div>
        </Card>
      </Section>

      <Section title="Display">
        <Card>
          {account && (
            <div>
              <div className="mb-1 text-muted">Show account money in</div>
              <div role="group" aria-label="Show account money in" className="flex rounded-lg bg-raised p-0.5">
                {([false, true] as const).map((v) => (
                  <button key={String(v)} aria-pressed={cash.inr === v} onClick={() => setInr(v)}
                    className={`flex-1 rounded-md py-2 text-[13px] font-semibold ${cash.inr === v ? "bg-accent text-white" : "text-muted"}`}>
                    {v ? "INR" : account.currency}
                  </button>
                ))}
              </div>
              <p className="mt-1 text-[11px] text-muted">Display only: 1 USD = 100 INR. Your wallet stays in USD.</p>
            </div>
          )}
          <div>
            <div className="mb-1 text-muted">Theme</div>
            <div role="group" aria-label="Theme" className="flex rounded-lg bg-raised p-0.5">
              {(["light", "dark"] as const).map((m) => (
                <button key={m} aria-pressed={mode === m} onClick={() => set({ mode: m })}
                  className={`flex-1 rounded-md py-2 text-[13px] font-semibold capitalize ${mode === m ? "bg-accent text-white" : "text-muted"}`}>{m}</button>
              ))}
            </div>
          </div>
          <div>
            <div className="mb-1 text-muted">Colour</div>
            <div className="flex gap-2">
              {ACCENTS.map((a) => (
                <button key={a} aria-pressed={accent === a} aria-label={`${a} colour`} onClick={() => set({ accent: a })}
                  className={`flex-1 rounded-lg border py-2 text-[12px] font-semibold capitalize ${accent === a ? "border-accent text-accent" : "border-line text-muted"}`}>{a}</button>
              ))}
            </div>
          </div>
        </Card>
      </Section>

      <Section title="More">
        <div className="divide-y divide-line/60 overflow-hidden rounded-xl border border-line bg-panel">
          <button className="block w-full px-3 py-3 text-left text-[14px]" onClick={() => useMobile.getState().setMode("portal")}>Open Client Portal</button>
          <button className="block w-full px-3 py-3 text-left text-[14px]" onClick={() => useUi.getState().openSecurity(true)}>Two-step sign-in</button>
          {isStaff(me?.role) && (
            <button className="block w-full px-3 py-3 text-left text-[14px]" onClick={() => useUi.getState().setView("admin")}>Back office</button>
          )}
          <button className="block w-full px-3 py-3 text-left text-[14px] text-down" onClick={() => void api.logout()}>Logout</button>
        </div>
      </Section>
    </div>
  );
}
