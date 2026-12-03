/* The navy bar across the top: the account on the left; the menu, balance, notifications, theme
 * and profile menu on the right. */
import { useEffect, useRef, useState } from "react";
import { isStaff } from "../admin/forms";
import { api } from "../api/client";
import { initials } from "../lib/name";
import { unit } from "../lib/currency";
import { useCash, useCurrency } from "../store/currency";
import { useMarket } from "../store/market";
import { useSession } from "../store/me";
import { useTheme } from "../store/theme";
import { useTrading } from "../store/trading";
import { useUi, type Page } from "../store/ui";
import { Icon, type IconName } from "./Icon";
import Logo from "./Logo";
import MarketSwitch from "./MarketSwitch";
import { NoticeBell } from "./Notices";
import { ChatButton } from "./SupportChat";

const PAGES: [Page, string, IconName][] = [
  ["dashboard", "Dashboard", "grid"], ["trade", "Trade", "chart"], ["orders", "Orders", "list"],
  ["portfolio", "Portfolio", "wallet"], ["funds", "Funds", "card"],
];

export default function TopBar() {
  const page = useUi((s) => s.page);
  const { accounts, login, state, online, switchAccount, openAccount } = useTrading();
  const cash = useCash();
  const setInr = useCurrency((s) => s.setInr);
  const feed = useMarket((s) => s.feed);
  const ping = useMarket((s) => s.pingMs);
  const selected = useMarket((s) => s.selected);
  const account = accounts.find((a) => a.login === login);
  const connected = feed === "online" && online;
  const link = connected ? `Connected${ping === null ? "" : ` · ${ping} ms`}` : feed === "connecting" ? "Connecting…" : "Disconnected";

  return (
    <header className="topbar relative z-30 flex flex-wrap items-center gap-x-3 gap-y-1.5 px-3 py-1.5">
      <Logo height={26} />
      <MarketSwitch />
      <select className="field w-auto py-1.5" aria-label="Active account" value={login ?? ""}
        onChange={(e) => switchAccount(Number(e.target.value))}>
        {accounts.length === 0 && <option value="">No account</option>}
        {accounts.map((a) => (
          <option key={a.login} value={a.login}>
            {a.login} · {a.account_type === "CENT" ? "Cent" : "Standard"} · {unit(a.currency, cash.inr)} · 1:{a.leverage}
          </option>
        ))}
      </select>
      {account && (
        <div role="group" aria-label="Show account money in" className="flex rounded-md bg-white/5 p-0.5" title="Display only: 1 USD = 100 INR. Your wallet stays in USD.">
          {([false, true] as const).map((v) => (
            <button key={String(v)} aria-pressed={cash.inr === v} onClick={() => setInr(v)}
              className={`rounded px-2.5 py-1 text-[12px] font-semibold ${cash.inr === v ? "bg-accent text-white" : "text-muted hover:text-ink"}`}>
              {v ? "INR" : account.currency}
            </button>
          ))}
        </div>
      )}
      {accounts.length === 0 && (
        <>
          <button className="btn" onClick={() => openAccount("STANDARD")}>Open Standard</button>
          <button className="btn" onClick={() => openAccount("CENT")}>Open Cent</button>
        </>
      )}
      {state?.margin_call && (
        <span role="alert" className="animate-pulse rounded bg-warn px-2 py-0.5 font-bold text-bg">
          MARGIN CALL {state.margin_level}%
        </span>
      )}
      {account && !account.trade_allowed && <span className="rounded bg-raised px-2 py-0.5 text-warn">Trading disabled</span>}

      <span className="ml-auto flex max-w-full flex-wrap items-center justify-end gap-3">
        <nav className="flex max-w-full overflow-x-auto rounded-lg bg-white/5 p-1" aria-label="Main menu">
          {PAGES.map(([id, label, icon]) => (
            <button key={id} aria-current={page === id ? "page" : undefined} onClick={() => useUi.getState().setPage(id)}
              className={`flex items-center gap-1.5 whitespace-nowrap rounded-md px-3 py-1.5 text-[13px] font-semibold ${page === id ? "bg-raised text-ink" : "text-muted hover:text-ink"}`}>
              <Icon name={icon} />{label}
            </button>
          ))}
        </nav>
        <button className="flex items-center gap-2 whitespace-nowrap rounded-full border border-line bg-white/5 px-3 py-1.5 font-semibold hover:bg-raised"
          title={state ? `Balance. Equity ${cash.text(state.equity)}, open profit ${cash.text(state.floating)}` : "Balance"}
          aria-label="Balance" onClick={() => useUi.getState().setPage("funds")}>
          <Icon name="wallet" />{cash.text(state?.balance)} {cash.unit}
        </button>
        <button className="btn-primary whitespace-nowrap py-1.5" disabled={login === null} title="New order (F9)"
          onClick={() => useUi.getState().openOrder(selected, "BUY")}>+ Order</button>
        <span className="flex items-center gap-1.5" role="status" data-testid="connection" title={link}>
          <span className={`h-2.5 w-2.5 rounded-full ${connected ? "bg-up" : feed === "connecting" ? "bg-warn" : "bg-down"}`} />
          {/* a good connection needs no words; a bad one does */}
          <span className={connected ? "sr-only" : "text-warn"}>{link}</span>
        </span>
        <ChatButton />
        <NoticeBell />
        <ThemeToggle />
        <ProfileMenu />
      </span>
    </header>
  );
}

/** One click between the light and dark looks; the icon shows what the click gives. */
function ThemeToggle() {
  const { mode, set } = useTheme();
  const label = mode === "light" ? "Dark theme" : "Light theme";
  return (
    <button className="flex h-9 w-9 items-center justify-center rounded-full hover:bg-raised" aria-label={label} title={label}
      onClick={() => set({ mode: mode === "light" ? "dark" : "light" })}>
      <Icon name={mode === "light" ? "moon" : "sun"} size={20} />
    </button>
  );
}

/** The round button with the user's initials, and the menu it opens. */
function ProfileMenu() {
  const me = useSession((s) => s.me);
  const login = useTrading((s) => s.login);
  const page = useUi((s) => s.page);
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLSpanElement>(null);

  useEffect(() => {
    if (!open) return;
    const outside = (e: MouseEvent) => { if (!box.current?.contains(e.target as Node)) setOpen(false); };
    const escape = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    window.addEventListener("mousedown", outside);
    window.addEventListener("keydown", escape);
    return () => { window.removeEventListener("mousedown", outside); window.removeEventListener("keydown", escape); };
  }, [open]);

  const item = (label: string, icon: IconName, act: () => void, extra = "") => (
    <li key={label} role="none">
      <button role="menuitem" className={`flex w-full items-center gap-4 px-4 py-3 text-left text-[14px] font-medium hover:bg-raised ${extra}`}
        onClick={() => { setOpen(false); act(); }}>
        <Icon name={icon} size={18} />{label}
      </button>
    </li>
  );
  const link = (label: string, icon: IconName, p: Page) =>
    item(label, icon, () => useUi.getState().setPage(p), page === p ? "bg-raised" : "");

  return (
    <span ref={box} className="relative">
      <button aria-haspopup="menu" aria-expanded={open} aria-label="Profile menu" onClick={() => setOpen(!open)}
        className="relative flex h-10 w-10 items-center justify-center rounded-full border border-line bg-black/30 text-sm font-bold hover:border-muted">
        {initials(me?.full_name)}
        <span className="absolute -bottom-0.5 -right-1 flex h-4 w-4 items-center justify-center rounded-full bg-accent text-white">
          <Icon name="menu" size={10} />
        </span>
      </button>
      {open && (
        <div className="absolute right-0 top-12 w-60 overflow-hidden rounded-xl border border-line bg-panel shadow-2xl">
          <div className="border-b border-line bg-raised/60 px-4 py-3">
            <div className="truncate text-[15px] font-bold">{me?.full_name ?? "—"}</div>
            <div className="text-muted">{login ?? "No account yet"}</div>
          </div>
          <ul role="menu" aria-label="Profile" className="py-1">
            {link("Profile", "user", "profile")}
            {link("Referral", "star", "referral")}
            {link("Price Alerts", "bell", "alerts")}
            {link("Reports", "bars", "reports")}
            {link("Support", "help", "support")}
            {isStaff(me?.role) && item("Back office", "grid", () => useUi.getState().setView("admin"))}
            {item("Logout", "logout", () => void api.logout(), "text-down")}
          </ul>
        </div>
      )}
    </span>
  );
}
