/* Where the phone layout is: Trading Platform or Client Portal, and the screen inside each. */
import { create } from "zustand";
import type { Page } from "../store/ui";

export type Mode = "platform" | "portal";
export type PlatformTab = "quotes" | "chart" | "trade" | "history" | "settings";
export type PortalTab = "home" | "funds" | "reports" | "support" | "more";
export type MoreView = "menu" | "profile" | "referral" | "alerts";

const KEY = "kt5.mobile.mode";

function stored(): Mode {
  try {
    return localStorage.getItem(KEY) === "portal" ? "portal" : "platform";
  } catch {
    return "platform";
  }
}

interface MobileNav {
  mode: Mode;
  tab: PlatformTab;
  portal: PortalTab;
  more: MoreView;
  setMode(mode: Mode): void;
  setTab(tab: PlatformTab): void;
  setPortal(tab: PortalTab): void;
  setMore(view: MoreView): void;
  /** Take the phone to the screen that holds what a desktop menu page held. */
  go(page: Page): void;
}

export const useMobile = create<MobileNav>((set) => ({
  mode: stored(),
  tab: "quotes",
  portal: "home",
  more: "menu",
  setMode(mode) {
    try {
      localStorage.setItem(KEY, mode);
    } catch {
      /* not remembered */
    }
    set({ mode });
  },
  setTab: (tab) => set({ tab }),
  setPortal: (portal) => set({ portal, more: "menu" }),
  setMore: (more) => set({ more }),
  go(page) {
    const portal = (portal: PortalTab, more: MoreView = "menu") => set({ mode: "portal", portal, more });
    const platform = (tab: PlatformTab) => set({ mode: "platform", tab });
    switch (page) {
      case "trade": return platform("chart");
      case "orders":
      case "portfolio": return platform("trade");
      case "dashboard": return portal("home");
      case "funds": return portal("funds");
      case "reports": return portal("reports");
      case "support": return portal("support");
      case "profile": return portal("more", "profile");
      case "referral": return portal("more", "referral");
      case "alerts": return portal("more", "alerts");
    }
  },
}));
