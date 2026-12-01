/* The support chat: whether it is open, and the conversation. */
import { create } from "zustand";
import { api, ApiError } from "../api/client";

export interface SupportMessage { id: number; sender: "CLIENT" | "BOT" | "STAFF"; body: string; at: string }
export interface Conversation { with_staff: boolean; waiting: boolean; unread: number; messages: SupportMessage[]; questions: string[] }

interface SupportState {
  open: boolean;
  chat: Conversation | null;
  error: string;
  busy: boolean;
  setOpen(open: boolean): void;
  load(): Promise<void>;
  send(body: string): Promise<boolean>;
  person(): Promise<void>;
  clear(): Promise<boolean>;
  reset(): void;
}

const why = (e: unknown) => (e instanceof ApiError ? e.message : String(e));

export const useSupport = create<SupportState>((set, get) => {
  let version = 0; // an answer asked for before a message was sent must not replace the newer one
  const apply = (chat: Conversation) => {
    set({ chat, error: "" });
    const last = chat.messages[chat.messages.length - 1];
    if (get().open && chat.unread && last) {
      set({ chat: { ...chat, unread: 0 } });
      void api.post("/api/v1/support/read", { id: last.id }).catch(() => undefined);
    }
  };
  const act = async (call: () => Promise<Conversation>) => {
    if (get().busy) return false;
    set({ busy: true });
    const mine = ++version;
    try {
      const chat = await call();
      if (mine === version) apply(chat);
      return true;
    } catch (e) {
      set({ error: why(e) });
      return false;
    } finally {
      set({ busy: false });
    }
  };
  return {
    open: false,
    chat: null,
    error: "",
    busy: false,
    setOpen(open) {
      set({ open });
      if (open) void get().load();
    },
    async load() {
      const mine = version;
      try {
        const chat = await api.get<Conversation>("/api/v1/support");
        if (mine === version) apply(chat);
      } catch (e) {
        if (get().open) set({ error: why(e) });
      }
    },
    send: (body) => act(() => api.post<Conversation>("/api/v1/support/messages", { body })),
    person: async () => { await act(() => api.post<Conversation>("/api/v1/support/human")); },
    clear: () => act(() => api.post<Conversation>("/api/v1/support/clear")),
    reset: () => { version++; set({ open: false, chat: null, error: "", busy: false }); },
  };
});
