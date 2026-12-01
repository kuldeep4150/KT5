/* Price alerts and notifications: the bell, pop-up messages, the new-alert window and the Alerts screen. */
import { useEffect, useRef, useState } from "react";
import type { Notice, PriceAlert } from "../api/types";
import { inRupees } from "../lib/currency";
import { useCurrency } from "../store/currency";
import { useMarket } from "../store/market";
import { useSession } from "../store/me";
import { unreadCount, useNotices } from "../store/notices";
import { useTrading } from "../store/trading";
import { useUi } from "../store/ui";
import { Icon } from "./Icon";
import { Modal, Stepper, stepPrice } from "./ui";

const POLL_MS = 8000;
const TOAST_MS = 10_000;
const time = (iso: string) => new Date(iso).toISOString().slice(0, 19).replace("T", " ");

/** Keeps the notification list fresh while the terminal is open. */
export function useNoticePolling() {
  const user = useSession((s) => s.me?.id);
  useEffect(() => {
    if (!user) return;
    useNotices.getState().start(user);
    let alive = true;
    let timer: ReturnType<typeof setTimeout>;
    const tick = async () => {
      await useNotices.getState().refresh();
      if (alive) timer = setTimeout(tick, POLL_MS);
    };
    void tick();
    return () => { alive = false; clearTimeout(timer); };
  }, [user]);
}

function open(n: Notice) {
  if (n.symbol) useMarket.getState().select(n.symbol);
  useUi.getState().setPage(n.kind === "ALERT" ? "trade" : n.kind === "RISK" ? "portfolio" : n.kind === "FUNDS" ? "funds" : "reports");
}

export function NoticeBell() {
  const { items, seen, loaded, error, markRead } = useNotices();
  const [shown, setShown] = useState(false);
  const [since, setSince] = useState(0); // what counted as unread when the list was opened
  const inr = useCurrency((s) => s.inr);
  const box = useRef<HTMLSpanElement>(null);
  const unread = unreadCount(items, seen);

  useEffect(() => { if (shown) markRead(); }, [shown, items, markRead]);
  useEffect(() => {
    if (!shown) return;
    const outside = (e: MouseEvent) => { if (!box.current?.contains(e.target as Node)) setShown(false); };
    const escape = (e: KeyboardEvent) => { if (e.key === "Escape") setShown(false); };
    window.addEventListener("mousedown", outside);
    window.addEventListener("keydown", escape);
    return () => { window.removeEventListener("mousedown", outside); window.removeEventListener("keydown", escape); };
  }, [shown]);

  return (
    <span ref={box} className="relative">
      <button className="relative flex h-9 w-9 items-center justify-center rounded-full hover:bg-raised" aria-expanded={shown} aria-label={`Notifications, ${unread} unread`}
        onClick={() => { if (!shown) setSince(seen); setShown(!shown); }}>
        <Icon name="bell" size={20} />
        {unread > 0 && (
          <span className="absolute -right-1.5 -top-1.5 rounded-full bg-sell px-1 text-[10px] font-bold leading-4 text-white">
            {unread > 9 ? "9+" : unread}
          </span>
        )}
      </button>
      {shown && (
        <div role="region" aria-label="Notifications"
          className="fixed inset-x-2 top-24 z-40 max-h-[60vh] overflow-auto rounded-lg border border-line bg-panel shadow-2xl sm:absolute sm:inset-x-auto sm:right-0 sm:top-9 sm:w-96">
          <div className="flex items-center justify-between border-b border-line px-3 py-2">
            <b>Notifications</b>
            <button className="text-accent" onClick={() => { setShown(false); useUi.getState().setPage("alerts"); }}>Price alerts</button>
          </div>
          <ul>
            {items.map((n) => (
              <li key={n.id} className="border-b border-line/60">
                <button className="block w-full px-3 py-2 text-left hover:bg-raised" onClick={() => { setShown(false); open(n); }}>
                  <span className="flex justify-between gap-2">
                    <b className={n.kind === "RISK" ? "text-warn" : ""}>{Date.parse(n.at) > since && <span className="mr-1 text-accent">●</span>}{n.title}</b>
                    <span className="shrink-0 text-[11px] text-muted">{time(n.at).slice(5, 16)}</span>
                  </span>
                  <span className="text-muted">{inRupees(n.text, inr)}{n.login ? ` Account ${n.login}.` : ""}</span>
                </button>
              </li>
            ))}
          </ul>
          {!items.length && <p className="p-4 text-center text-muted">{loaded ? "Nothing in the last 30 days" : error || "Loading…"}</p>}
        </div>
      )}
    </span>
  );
}

/** Short messages for what has just happened. */
export function Toasts() {
  const toasts = useNotices((s) => s.toasts);
  return (
    <div className="pointer-events-none fixed bottom-3 right-3 z-40 flex w-80 max-w-[calc(100%-1.5rem)] flex-col gap-2" aria-live="polite">
      {toasts.map((n) => <Toast key={n.id} n={n} />)}
    </div>
  );
}

function Toast({ n }: { n: Notice }) {
  const inr = useCurrency((s) => s.inr);
  const dismiss = useNotices((s) => s.dismiss);
  useEffect(() => {
    const t = setTimeout(() => dismiss(n.id), TOAST_MS);
    return () => clearTimeout(t);
  }, [n.id, dismiss]);
  return (
    <div role="status" className="pointer-events-auto flex gap-2 rounded-lg border border-accent bg-panel p-3 shadow-2xl">
      <button className="flex-1 text-left" onClick={() => { dismiss(n.id); open(n); }}>
        <b className="block">{n.title}</b><span className="text-muted">{inRupees(n.text, inr)}</span>
      </button>
      <button className="self-start px-1 text-muted hover:text-ink" aria-label="Dismiss" onClick={() => dismiss(n.id)}>✕</button>
    </div>
  );
}

export function AlertDialog() {
  const symbol = useUi((s) => s.alertSymbol);
  if (!symbol) return null;
  return <AlertForm key={symbol} symbol={symbol} />;
}

function AlertForm({ symbol }: { symbol: string }) {
  const symbols = useMarket((s) => s.symbols);
  const spec = useMarket((s) => s.specs[symbol]);
  const q = useMarket((s) => s.quotes[symbol]);
  const login = useTrading((s) => s.login);
  const openAlert = useUi((s) => s.openAlert);
  const [price, setPrice] = useState("");
  const [note, setNote] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  if (!spec) return null;
  const valid = /^\d+(\.\d+)?$/.test(price) && Number(price) > 0;

  const save = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!valid || busy) return;
    setBusy(true);
    const problem = await useNotices.getState().addAlert({ symbol, price, note: note || undefined, login: login ?? undefined });
    setBusy(false);
    if (problem) setError(problem);
    else openAlert(null);
  };

  return (
    <Modal title={`Price alert — ${symbol}`} onClose={() => openAlert(null)}>
      <form className="space-y-3" onSubmit={save}>
        <div className="flex items-end gap-2">
          <label className="flex-1"><span className="mb-1 block text-muted">Symbol</span>
            <select className="field" value={symbol} onChange={(e) => openAlert(e.target.value)}>
              {symbols.map((s) => <option key={s}>{s}</option>)}
            </select>
          </label>
          <div className="text-right"><div className="text-muted">Price now (bid)</div><b className="text-sm">{q?.b ?? "—"}</b></div>
        </div>
        <Stepper label="Tell me when the price reaches" value={price} onChange={(v) => { setPrice(v); setError(""); }}
          placeholder="Enter price" onStep={(d) => setPrice(stepPrice(price, d, q?.b ?? "0", spec.digits))} />
        <label className="block"><span className="mb-1 block text-muted">Note (optional)</span>
          <input className="field" maxLength={120} value={note} onChange={(e) => setNote(e.target.value)} />
        </label>
        <p className="text-muted">An alert only tells you. It never places a trade. It shows on this website while you are signed in.</p>
        {error && <p role="alert" className="text-down">{error}</p>}
        <button className="btn-primary w-full py-2" disabled={!valid || busy}>{busy ? "Saving…" : "Set alert"}</button>
      </form>
    </Modal>
  );
}

export function AlertsPage() {
  const alerts = useNotices((s) => s.alerts);
  const error = useNotices((s) => s.error);
  const selected = useMarket((s) => s.selected);
  const [tab, setTab] = useState<PriceAlert["status"]>("ACTIVE");
  useEffect(() => { void useNotices.getState().refreshAlerts(); }, []);
  const shown = (alerts ?? []).filter((a) => a.status === tab);
  const count = (s: PriceAlert["status"]) => (alerts ?? []).filter((a) => a.status === s).length;
  const reached = tab === "TRIGGERED";
  const head = ["Symbol", "Alert when", reached ? "Reached at" : "Price now", reached ? "Time (UTC)" : "Set (UTC)", "Note", ""];

  return (
    <section className="flex h-full flex-col bg-panel" aria-label="Price alerts">
      <div className="flex shrink-0 flex-wrap items-center gap-3 border-b border-line px-3">
        <h1 className="py-2 text-sm font-semibold">Price alerts</h1>
        <div role="tablist" className="flex">
          {(["ACTIVE", "TRIGGERED"] as const).map((t) => (
            <button key={t} role="tab" aria-selected={tab === t} className={`tab ${tab === t ? "tab-on" : ""}`} onClick={() => setTab(t)}>
              {t === "ACTIVE" ? "Waiting" : "Reached"} ({count(t)})
            </button>
          ))}
        </div>
        <button className="btn-primary ml-auto" disabled={!selected} onClick={() => useUi.getState().openAlert(selected)}>New alert</button>
      </div>
      {error && <p role="alert" className="px-3 py-1 text-down">{error}</p>}
      <div className="min-h-0 flex-1 overflow-auto">
        <table className="w-full border-collapse" aria-label={reached ? "Reached alerts" : "Waiting alerts"}>
          <thead><tr>{head.map((h, i) => <th key={i} className="th">{h}</th>)}</tr></thead>
          <tbody>{shown.map((a) => <AlertRow key={a.id} a={a} />)}</tbody>
        </table>
        {!shown.length && (
          <p className="p-4 text-center text-muted">
            {alerts === null ? "Loading…" : reached ? "No alert has been reached yet" : "No alerts. Press New alert, or the 🔔 on a symbol in the list."}
          </p>
        )}
      </div>
    </section>
  );
}

function AlertRow({ a }: { a: PriceAlert }) {
  const bid = useMarket((s) => s.quotes[a.symbol]?.b);
  const reached = a.status === "TRIGGERED";
  return (
    <tr className="border-b border-line/50">
      <td className="td font-semibold">{a.symbol}</td>
      <td className="td">{a.direction === "ABOVE" ? "▲ rises to" : "▼ falls to"} <b>{a.price}</b></td>
      <td className="td">{(reached ? a.triggered_price : bid) ?? "—"}</td>
      <td className="td text-muted">{time(reached && a.triggered_at ? a.triggered_at : a.created_at)}</td>
      <td className="td max-w-xs truncate text-muted" title={a.note ?? ""}>{a.note ?? ""}</td>
      <td className="td">
        <button className="btn px-1.5 py-0" aria-label={`Delete alert ${a.symbol} ${a.price}`}
          onClick={() => void useNotices.getState().removeAlert(a.id)}>✕</button>
      </td>
    </tr>
  );
}
