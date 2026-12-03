/* The phone layout: two modes, Trading Platform (five tabs like MetaTrader) and Client Portal (CRM). */
import { useEffect } from "react";
import Chart from "../components/Chart";
import { Icon, type IconName } from "../components/Icon";
import Logo from "../components/Logo";
import MarketSwitch from "../components/MarketSwitch";
import MarketWatch from "../components/MarketWatch";
import { NoticeBell } from "../components/Notices";
import { FundsPage } from "../components/Pages";
import Reports from "../components/Reports";
import { SupportPage } from "../components/Extras";
import { useMarket } from "../store/market";
import { useTrading } from "../store/trading";
import { useUi } from "../store/ui";
import MobileHistory from "./MobileHistory";
import MobileSettings from "./MobileSettings";
import MobileTrade from "./MobileTrade";
import { useMobile, type PlatformTab, type PortalTab } from "./nav";
import PortalHome from "./PortalHome";
import PortalMore from "./PortalMore";

const PLATFORM: [PlatformTab, string, IconName][] = [
  ["quotes", "Quotes", "list"], ["chart", "Chart", "chart"], ["trade", "Trade", "trend"],
  ["history", "History", "bars"], ["settings", "Settings", "menu"],
];
const PORTAL: [PortalTab, string, IconName][] = [
  ["home", "Home", "grid"], ["funds", "Funds", "card"], ["reports", "Reports", "bars"],
  ["support", "Support", "help"], ["more", "More", "menu"],
];

export default function MobileApp() {
  const { mode, tab, portal, setMode, setTab, setPortal } = useMobile();
  const feed = useMarket((s) => s.feed);
  const online = useTrading((s) => s.online);
  const connected = feed === "online" && online;

  // The desktop pages call setPage to move around; on the phone that means "go to the matching screen".
  useEffect(() => {
    const previous = useUi.getState().setPage;
    useUi.setState({ setPage: (page) => { useUi.setState({ page }); useMobile.getState().go(page); } });
    return () => useUi.setState({ setPage: previous });
  }, []);

  const tabs = mode === "platform" ? PLATFORM : PORTAL;
  const current: string = mode === "platform" ? tab : portal;

  return (
    <div className="flex h-[100dvh] flex-col bg-bg text-ink" style={{ paddingTop: "env(safe-area-inset-top)" }}>
      <header className="topbar flex shrink-0 items-center gap-2 px-2.5 py-1.5">
        <Logo height={20} surface="dark" />
        <div role="tablist" aria-label="Section" className="flex flex-1 rounded-lg bg-white/10 p-0.5">
          {([["platform", "Trading Platform"], ["portal", "Client Portal"]] as const).map(([id, label]) => (
            <button key={id} role="tab" aria-selected={mode === id} onClick={() => setMode(id)}
              className={`flex-1 rounded-md py-1 text-[11px] font-semibold ${mode === id ? "bg-accent text-white" : "text-muted"}`}>{label}</button>
          ))}
        </div>
        <span role="status" data-testid="connection" title={connected ? "Connected" : "Disconnected"}
          className={`h-2.5 w-2.5 shrink-0 rounded-full ${connected ? "bg-up" : feed === "connecting" ? "bg-warn" : "bg-down"}`} />
        <NoticeBell />
      </header>

      {mode === "platform" && (tab === "quotes" || tab === "chart" || tab === "trade") && (
        <div className="topbar shrink-0 border-t border-white/10 px-2.5 pb-1.5 pt-1"><MarketSwitch compact /></div>
      )}

      <main className="min-h-0 flex-1 overflow-hidden">
        {mode === "platform" && tab === "quotes" && <div className="h-full overflow-auto"><MarketWatch /></div>}
        {mode === "platform" && tab === "chart" && <Chart />}
        {mode === "platform" && tab === "trade" && <MobileTrade />}
        {mode === "platform" && tab === "history" && <MobileHistory />}
        {mode === "platform" && tab === "settings" && <MobileSettings />}
        {mode === "portal" && portal === "home" && <PortalHome />}
        {mode === "portal" && portal === "funds" && <div className="h-full overflow-auto"><FundsPage /></div>}
        {mode === "portal" && portal === "reports" && <div className="h-full overflow-auto"><Reports /></div>}
        {mode === "portal" && portal === "support" && <div className="h-full overflow-auto"><SupportPage /></div>}
        {mode === "portal" && portal === "more" && <PortalMore />}
      </main>

      <nav aria-label={mode === "platform" ? "Trading platform" : "Client portal"} className="topbar grid shrink-0 grid-cols-5 border-t border-line"
        style={{ paddingBottom: "env(safe-area-inset-bottom)" }}>
        {tabs.map(([id, label, icon]) => (
          <button key={id} aria-current={current === id ? "page" : undefined}
            onClick={() => (mode === "platform" ? setTab(id as PlatformTab) : setPortal(id as PortalTab))}
            className={`flex flex-col items-center gap-0 py-1 text-[10px] font-semibold ${current === id ? "text-accent" : "text-muted"}`}>
            <Icon name={icon} size={18} />{label}
          </button>
        ))}
      </nav>
    </div>
  );
}
