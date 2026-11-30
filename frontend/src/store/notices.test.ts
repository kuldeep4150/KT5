import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "../api/client";
import type { Notice } from "../api/types";
import { useJournal } from "./journal";
import { unreadCount, useNotices } from "./notices";
import { resetSession } from "./session";

const note = (id: string, at: string): Notice => ({ id, kind: "ALERT", at, title: id, text: "", symbol: null, login: null });
const first = note("alert:1", "2026-11-30T10:00:00Z");
const second = note("alert:2", "2026-11-30T11:00:00Z");

afterEach(() => {
  vi.restoreAllMocks();
  resetSession();
});

describe("notifications", () => {
  it("announces only what appears after the first load, and counts unread until read", async () => {
    const get = vi.spyOn(api, "get").mockResolvedValueOnce([first]).mockResolvedValue([second, first]);
    useNotices.getState().start("u1");
    await useNotices.getState().refresh();
    expect(useNotices.getState().toasts).toEqual([]);
    await useNotices.getState().refresh();
    expect(useNotices.getState().toasts.map((n) => n.id)).toEqual(["alert:2"]);
    await useNotices.getState().refresh();
    expect(useJournal.getState().entries).toHaveLength(1); // said once
    expect(unreadCount(useNotices.getState().items, useNotices.getState().seen)).toBe(2);
    useNotices.getState().markRead();
    expect(unreadCount(useNotices.getState().items, useNotices.getState().seen)).toBe(0);
    expect(get).toHaveBeenCalledTimes(3);
  });

  it("drops an answer that arrives after sign-out", async () => {
    let answer: (v: Notice[]) => void = () => {};
    vi.spyOn(api, "get").mockReturnValue(new Promise((r) => { answer = r as typeof answer; }));
    useNotices.getState().start("u1");
    const pending = useNotices.getState().refresh();
    resetSession();
    answer([first]);
    await pending;
    expect(useNotices.getState()).toMatchObject({ user: null, items: [], toasts: [] });
  });
});
