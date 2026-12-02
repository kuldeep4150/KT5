/* Client Portal home: the wallet with deposit, withdraw and transfer, a CRM-style menu, then the dashboard. */
import { useState } from "react";
import { AddFunds } from "../components/Deposits";
import Dashboard from "../components/Dashboard";
import { Icon, type IconName } from "../components/Icon";
import { Transfer, WalletCard, useWallet } from "../components/Wallet";
import { Withdraw } from "../components/Withdrawals";
import { useMobile, type MoreView, type PortalTab } from "./nav";

const TILES: [string, IconName, PortalTab, MoreView?][] = [
  ["Funds", "card", "funds"],
  ["Reports", "bars", "reports"],
  ["Profile", "user", "more", "profile"],
  ["Referral", "star", "more", "referral"],
  ["Price alerts", "bell", "more", "alerts"],
  ["Support", "help", "support"],
];

export default function PortalHome() {
  const [open, setOpen] = useState<"add" | "withdraw" | "transfer" | null>(null);
  const [version, setVersion] = useState(0);
  const { wallet, error } = useWallet(version);
  const changed = () => setVersion((n) => n + 1);
  const close = () => setOpen(null);
  const nav = useMobile();

  return (
    <div className="h-full overflow-auto bg-bg pb-4">
      <WalletCard wallet={wallet} error={error} onAdd={() => setOpen("add")} onWithdraw={() => setOpen("withdraw")} onTransfer={() => setOpen("transfer")} />
      <nav aria-label="Client portal menu" className="grid grid-cols-3 gap-2 p-3">
        {TILES.map(([label, icon, tab, more]) => (
          <button key={label} onClick={() => { nav.setPortal(tab); if (more) nav.setMore(more); }}
            className="flex flex-col items-center gap-1.5 rounded-xl border border-line bg-panel py-3 text-[12px] font-semibold">
            <span className="flex h-9 w-9 items-center justify-center rounded-full bg-accent/15 text-accent"><Icon name={icon} size={18} /></span>
            {label}
          </button>
        ))}
      </nav>
      <Dashboard />
      {open === "transfer" && <Transfer balance={wallet?.balance ?? "0.00"} onClose={close} onDone={changed} />}
      {open === "withdraw" && <Withdraw balance={wallet?.balance ?? "0.00"} onClose={close} onSent={() => { changed(); nav.setPortal("funds"); }} />}
      {open === "add" && <AddFunds onClose={close} onSent={() => { changed(); nav.setPortal("funds"); }} />}
    </div>
  );
}
