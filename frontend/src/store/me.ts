import { create } from "zustand";

export interface Me {
  id: string; email: string; role: string; full_name: string; mfa_enabled: boolean; created_at?: string;
  phone?: string | null;
  referral_code?: string | null;
  client_id?: number | null;
}

/** The signed-in user (null until loaded, and after sign-out). */
export const useSession = create<{ me: Me | null; setMe(me: Me | null): void }>((set) => ({
  me: null,
  setMe: (me) => set({ me }),
}));
