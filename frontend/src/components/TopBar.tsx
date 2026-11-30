import { isStaff } from "../admin/forms";
import { api } from "../api/client";
import { money, signClass } from "../lib/num";
import { useMarket } from "../store/market";
import { useSession } from "../store/me";
import { useTrading } from "../store/trading";
import { ACCENTS, useTheme } from "../store/theme";
import { useUi, type Page } from "../store/ui";

const PAGES: [Page, string][] = [["trade", "Trade"], ["orders", "Orders"], ["portfolio", "Portfolio"], ["funds", "Funds"]];

export default function TopBar() {
  const page = useUi((s) => s.page);
  const { accounts, login, state, online, switchAccount, openAccount } = useTrading();
  const feed = useMarket((s) => s.feed);
  const ping = useMarket((s) => s.pingMs);
  const selected = useMarket((s) => s.selected);
  const role = useSession((s) => s.me?.role);
  const account = accounts.find((a) => a.login === login);
  const connected = feed === "online" && online;

  const Stat = ({ label, value, cls = "" }: { label: string; value: string; cls?: string }) => (
    <span className="whitespace-nowrap"><span className="text-muted">{label} </span><b className={cls}>{value}</b></span>
  );

  return (
    <header className="flex flex-wrap items-center gap-x-4 gap-y-1 border-b border-line bg-panel px-3 py-1.5">
      <strong className="rounded bg-accent px-2 py-1 text-sm text-white">KT5</strong>
      <nav className="flex rounded-md bg-raised p-0.5" aria-label="Main menu">
        {PAGES.map(([id, label]) => (
          <button key={id} aria-current={page === id ? "page" : undefined} onClick={() => useUi.getState().setPage(id)}
            className={`rounded px-3 py-1 font-medium ${page === id ? "bg-accent text-white" : "text-muted hover:text-ink"}`}>
            {label}
          </button>
        ))}
      </nav>
      <select className="field w-auto" aria-label="Active account" value={login ?? ""}
        onChange={(e) => switchAccount(Number(e.target.value))}>
        {accounts.length === 0 && <option value="">No account</option>}
        {accounts.map((a) => (
          <option key={a.login} value={a.login}>
            {a.login} · {a.account_type === "CENT" ? "Cent" : "Standard"} · {a.currency} · 1:{a.leverage}
          </option>
        ))}
      </select>
      {accounts.length === 0 && (
        <>
          <button className="btn" onClick={() => openAccount("STANDARD")}>Open Standard</button>
          <button className="btn" onClick={() => openAccount("CENT")}>Open Cent</button>
        </>
      )}
      {state && (
        <span className="flex flex-wrap gap-x-4">
          <Stat label="Balance" value={`${money(state.balance)} ${state.currency}`} />
          <Stat label="Equity" value={money(state.equity)} />
          <Stat label="P/L" value={money(state.floating)} cls={signClass(state.floating)} />
        </span>
      )}
      {state?.margin_call && (
        <span role="alert" className="animate-pulse rounded bg-warn px-2 py-0.5 font-bold text-bg">
          MARGIN CALL {state.margin_level}%
        </span>
      )}
      {account && !account.trade_allowed && <span className="rounded bg-raised px-2 py-0.5 text-warn">Trading disabled</span>}
      <span className="ml-auto flex flex-wrap items-center justify-end gap-3">
        <span className="flex items-center gap-1.5" role="status" data-testid="connection">
          <span className={`h-2 w-2 rounded-full ${connected ? "bg-up" : feed === "connecting" ? "bg-warn" : "bg-down"}`} />
          {connected ? `Connected${ping === null ? "" : ` · ${ping} ms`}` : feed === "connecting" ? "Connecting…" : "Disconnected"}
        </span>
        {isStaff(role) && <button className="btn" onClick={() => useUi.getState().setView("admin")}>Back office</button>}
        <button className="btn-primary whitespace-nowrap" disabled={login === null} onClick={() => useUi.getState().openOrder(selected, "BUY")}>
          New Order (F9)
        </button>
        <Appearance />
        <button className="btn" onClick={() => useUi.getState().openSecurity(true)}>Security</button>
        <button className="btn" onClick={() => void api.logout()} data-account={account?.currency}>Sign out</button>
      </span>
    </header>
  );
}

const SWATCH = { blue: "bg-[#1f68dc]", indigo: "bg-[#4f46e5]", teal: "bg-[#0c7a70]", purple: "bg-[#7e3acd]" };

/** Light or dark, and the highlight colour. Remembered in this browser. */
function Appearance() {
  const { mode, accent, set } = useTheme();
  return (
    <span className="flex items-center gap-1.5" role="group" aria-label="Appearance">
      <button className="btn" aria-label={`Switch to ${mode === "light" ? "dark" : "light"} theme`}
        onClick={() => set({ mode: mode === "light" ? "dark" : "light" })}>
        {mode === "light" ? "☾ Dark" : "☀ Light"}
      </button>
      {ACCENTS.map((a) => (
        <button key={a} aria-label={`${a} colour`} aria-pressed={accent === a} title={`${a} colour`} onClick={() => set({ accent: a })}
          className={`h-4 w-4 rounded-full ${SWATCH[a]} ${accent === a ? "ring-2 ring-ink ring-offset-1 ring-offset-panel" : ""}`} />
      ))}
    </span>
  );
}
