import { useState } from "react";
import { api } from "../api/client";
import { useSession } from "../store/me";
import { useUi } from "../store/ui";
import AdminActivity from "./AdminActivity";
import Clients from "./Clients";
import Deposits from "./Deposits";
import Email from "./Email";
import Ledgers from "./Ledgers";
import { useLoad } from "./common";
import { canWrite } from "./forms";
import Overview from "./Overview";
import Positions from "./Positions";
import Support, { type Threads } from "./Support";
import Logo from "../components/Logo";
import { Groups, Symbols } from "./Settings";
import { Audit, Bridge } from "./System";
import Withdrawals from "./Withdrawals";

const ALL_TABS = ["Overview", "Positions", "Clients", "Deposits", "Withdrawals", "Support", "Ledgers", "Symbols", "Groups & limits", "Price feed", "Email", "Audit", "Admin Activity"] as const;
type Tab = (typeof ALL_TABS)[number];
// An ADMIN is a sub-broker: only their own clients, never the company's money, prices or settings.
const BROKER_TABS: Tab[] = ["Positions", "Clients", "Support", "Admin Activity"];

export default function AdminApp() {
  const me = useSession((s) => s.me)!;
  const TABS = me.role === "ADMIN" ? BROKER_TABS : ALL_TABS.filter((t) => t !== "Admin Activity" || me.role === "SUPERADMIN");
  const [tab, setTab] = useState<Tab>(TABS[0]);
  const writer = canWrite(me.role); // the server enforces this; the UI only reflects it
  const waiting = useLoad<Threads>("/api/v1/admin/support?waiting=true&limit=1", 15_000).data?.waiting ?? 0;
  return (
    <div className="flex h-full flex-col">
      <header className="flex flex-wrap items-center gap-3 border-b border-line bg-panel px-3 py-1.5">
        <Logo height={22} /><strong className="text-sm">Back office</strong>
        <nav role="tablist" className="flex flex-wrap">
          {TABS.map((t) => <button key={t} role="tab" aria-selected={tab === t} className={`tab ${tab === t ? "tab-on" : ""}`} onClick={() => setTab(t)}>
            {t}{t === "Support" && waiting > 0 && <span className="ml-1 rounded-full bg-sell px-1.5 text-[10px] font-bold text-white">{waiting}</span>}
          </button>)}
        </nav>
        <span className="ml-auto flex items-center gap-2">
          <span className="text-muted">{me.email} · {me.role}{writer ? "" : " (read only)"}</span>
          <button className="btn" onClick={() => useUi.getState().setView("terminal")}>Trading terminal</button>
          <button className="btn" onClick={() => useUi.getState().openSecurity(true)}>Security</button>
          <button className="btn" onClick={() => void api.logout()}>Sign out</button>
        </span>
      </header>
      <main className="min-h-0 flex-1 overflow-auto p-3">
        {tab === "Overview" && <Overview />}
        {tab === "Positions" && <Positions />}
        {tab === "Clients" && <Clients writer={writer} role={me.role} />}
        {tab === "Deposits" && <Deposits writer={writer} role={me.role} />}
        {tab === "Withdrawals" && <Withdrawals writer={writer} />}
        {tab === "Support" && <Support writer={writer} />}
        {tab === "Ledgers" && <Ledgers />}
        {tab === "Symbols" && <Symbols writer={writer} />}
        {tab === "Groups & limits" && <Groups writer={writer} />}
        {tab === "Price feed" && <Bridge />}
        {tab === "Email" && <Email boss={me.role === "SUPERADMIN"} />}
        {tab === "Audit" && <Audit />}
        {tab === "Admin Activity" && <AdminActivity boss={me.role === "SUPERADMIN"} />}
      </main>
    </div>
  );
}
