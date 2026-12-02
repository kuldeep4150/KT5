/* Client Portal "More": profile, referral and price alerts, each opened from a short menu. */
import { AlertsPage } from "../components/Notices";
import { ReferralPage } from "../components/Extras";
import Profile from "../components/Profile";
import { Icon, type IconName } from "../components/Icon";
import { useMobile, type MoreView } from "./nav";

const ITEMS: [Exclude<MoreView, "menu">, string, IconName][] = [
  ["profile", "Profile", "user"],
  ["referral", "Referral", "star"],
  ["alerts", "Price alerts", "bell"],
];

export default function PortalMore() {
  const more = useMobile((s) => s.more);
  const setMore = useMobile((s) => s.setMore);
  if (more === "menu") {
    return (
      <div className="h-full overflow-auto bg-bg p-3">
        <ul className="divide-y divide-line/60 overflow-hidden rounded-xl border border-line bg-panel">
          {ITEMS.map(([id, label, icon]) => (
            <li key={id}>
              <button className="flex w-full items-center gap-3 px-4 py-4 text-left text-[15px] font-medium" onClick={() => setMore(id)}>
                <Icon name={icon} size={18} />{label}
              </button>
            </li>
          ))}
        </ul>
      </div>
    );
  }
  return (
    <div className="flex h-full flex-col bg-bg">
      <button className="flex shrink-0 items-center gap-1 border-b border-line px-3 py-2.5 text-left text-[14px] font-semibold text-accent" onClick={() => setMore("menu")}>
        ‹ Back
      </button>
      <div className="min-h-0 flex-1 overflow-auto">
        {more === "profile" && <Profile />}
        {more === "referral" && <ReferralPage />}
        {more === "alerts" && <AlertsPage />}
      </div>
    </div>
  );
}
