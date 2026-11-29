import { create } from "zustand";

export type Level = "info" | "ok" | "warn" | "error";
export interface Entry { id: number; time: number; level: Level; source: string; message: string }

interface JournalState {
  entries: Entry[];
  log(level: Level, source: string, message: string): void;
  clear(): void;
}

let nextId = 1;

export const useJournal = create<JournalState>((set) => ({
  entries: [],
  log: (level, source, message) =>
    set((st) => ({ entries: [{ id: nextId++, time: Date.now(), level, source, message }, ...st.entries].slice(0, 500) })),
  clear: () => set({ entries: [] }),
}));

export const journal = (level: Level, source: string, message: string) =>
  useJournal.getState().log(level, source, message);
