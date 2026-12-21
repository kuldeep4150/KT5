import OpenAccount from "./components/OpenAccount";
import { useEffect, useRef, useState } from "react";
import { api, ApiError } from "./api/client";
import type { Spec } from "./api/types";
import AdminApp from "./admin/AdminApp";
import { isStaff } from "./admin/forms";
import Chart from "./components/Chart";
import Dashboard from "./components/Dashboard";
import { ModifyOrderDialog, ModifyPositionDialog } from "./components/EditDialogs";
import { ReferralPage, SupportPage } from "./components/Extras";
import Login from "./components/Login";
import MarketWatch from "./components/MarketWatch";
import { TradeError } from "./components/TradeError";
import { AlertDialog, AlertsPage, Toasts, useNoticePolling } from "./components/Notices";
import { SupportChat } from "./components/SupportChat";
import OrderModal from "./components/OrderModal";
import Profile from "./components/Profile";
import Reports from "./components/Reports";
import { FundsPage, OrdersPage, PortfolioPage } from "./components/Pages";
import SecurityDialog from "./components/SecurityDialog";
import Splitter from "./components/Splitter";
import Ticker from "./components/Ticker";
import Toolbox from "./components/Toolbox";
import TopBar from "./components/TopBar";
import { journal } from "./store/journal";
import { useLayout } from "./store/layout";
import { useSession, type Me } from "./store/me";
import { resetSession } from "./store/session";
import { useMarket } from "./store/market";
import { useTrading } from "./store/trading";
import { useUi } from "./store/ui";
import MobileApp from "./mobile/MobileApp";
import { useIsMobile } from "./mobile/useIsMobile";
import { QuoteSocket } from "./ws/quotes";

const POLL_MS = 1000;

export default function App() {
  const [loggedIn, setLoggedIn] = useState(api.loggedIn);
  useEffect(() => {
    api.onLogout = () => {
      resetSession();
      setLoggedIn(false);
    };
  }, []);
  return loggedIn ? <SignedIn /> : <Login onDone={() => setLoggedIn(true)} />;
}

function SignedIn() {
  const me = useSession((s) => s.me);
  const view = useUi((s) => s.view);
  useEffect(() => {
    let alive = true;
    let timer: ReturnType<typeof setTimeout>;
    const load = () =>
      api.get<Me>("/api/v1/auth/me")
        .then((m) => alive && useSession.getState().setMe(m))
        .catch(() => { if (alive) timer = setTimeout(load, 3000); });
    void load();
    return () => { alive = false; clearTimeout(timer); };
  }, []);
  // the back office needs a staff role; the server checks every request regardless
  return (
    <>
      {view === "admin" && isStaff(me?.role) ? <AdminApp /> : <Terminal />}
      <SecurityDialog />
    </>
  );
}

function Terminal() {
  const mobile = useIsMobile();
  const login = useTrading((s) => s.login);
  const accounts = useTrading((s) => s.accounts);
  const accountsLoaded = useTrading((s) => s.accountsLoaded);
  const page = useUi((s) => s.page);
  const { watch, tools } = useLayout();
  useNoticePolling();
  const socket = useRef<QuoteSocket | null>(null);

  useEffect(() => {
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    // instrument specs are needed by every panel: retry until they arrive
    const boot = async () => {
      try {
        useMarket.getState().setSpecs(await api.get<Spec[]>("/api/v1/market/specs"));
        await useTrading.getState().loadAccounts();
      } catch (e) {
        if (cancelled) return;
        journal("error", "Terminal", e instanceof ApiError ? `${e.code}: ${e.message}` : String(e));
        timer = setTimeout(boot, 3000);
      }
    };
    void boot();
    socket.current = new QuoteSocket();
    socket.current.start(useTrading.getState().login);
    return () => {
      cancelled = true;
      clearTimeout(timer);
      socket.current?.stop();
    };
  }, []);

  useEffect(() => socket.current?.setAccount(login), [login]);

  // account polling: one request cycle at a time, never overlapping
  useEffect(() => {
    let alive = true;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      await useTrading.getState().refresh();
      if (alive) timer = setTimeout(tick, POLL_MS);
    };
    void tick();
    return () => {
      alive = false;
      clearTimeout(timer);
    };
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "F9") {
        e.preventDefault();
        useUi.getState().openOrder(useMarket.getState().selected, "BUY");
      }
      if (e.key === "Escape") {
        const ui = useUi.getState();
        ui.openOrder(null);
        ui.openSecurity(false);
        ui.openAlert(null);
        ui.editPosition(null);
        ui.editPending(null);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  // a new client has no trading account yet: that is the first thing to do
  if (accountsLoaded && accounts.length === 0) {
    return (
      <>
        <OpenAccount />
        <Toasts />
      </>
    );
  }

  if (mobile) {
    return (
      <>
        <MobileApp />
        <OrderModal />
        <AlertDialog />
        <Toasts />
        <TradeError />
        <SupportChat />
        <ModifyPositionDialog />
        <ModifyOrderDialog />
      </>
    );
  }

  return (
    <div className="flex h-full flex-col overflow-y-auto md:overflow-hidden">
      <TopBar />
      <Ticker />
      {/* phones: panels keep a usable height and the page scrolls; wider screens: fixed grid */}
      <div className="flex shrink-0 flex-col md:min-h-0 md:flex-1 md:shrink md:flex-row">
        {/* on phones the other screens get the whole width; the list lives on the Trade screen */}
        <aside style={{ "--watch": `${watch}px` } as React.CSSProperties}
          className={`h-96 shrink-0 border-b border-line md:block md:h-auto md:w-[var(--watch)] md:max-w-[50vw] md:border-b-0 ${page === "trade" ? "" : "hidden"}`}>
          <MarketWatch />
        </aside>
        <Splitter panel="watch" label="Width of the symbol list" />
        <main className="flex min-w-0 shrink-0 flex-col md:min-h-0 md:flex-1 md:shrink">
          {page === "trade" && (
            <>
              <div className="h-96 shrink-0 md:h-auto md:min-h-0 md:flex-1 md:shrink"><Chart /></div>
              <Splitter panel="tools" label="Height of the trade panel" />
              <div style={{ "--tools": `${tools}px` } as React.CSSProperties}
                className="h-64 shrink-0 border-t border-line md:h-[var(--tools)] md:max-h-[60vh] md:border-t-0"><Toolbox /></div>
            </>
          )}
          {page !== "trade" && (
            <div className="h-[32rem] shrink-0 md:h-auto md:min-h-0 md:flex-1 md:shrink">
              {page === "dashboard" && <Dashboard />}
              {page === "orders" && <OrdersPage />}
              {page === "portfolio" && <PortfolioPage />}
              {page === "funds" && <FundsPage />}
              {page === "reports" && <Reports />}
              {page === "alerts" && <AlertsPage />}
              {page === "profile" && <Profile />}
              {page === "referral" && <ReferralPage />}
              {page === "support" && <SupportPage />}
            </div>
          )}
        </main>
      </div>
      <OrderModal />
      <AlertDialog />
      <Toasts />
        <TradeError />
      <SupportChat />
      <ModifyPositionDialog />
      <ModifyOrderDialog />
    </div>
  );
}
