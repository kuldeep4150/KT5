/* Back office: clients waiting in the support chat, and the team's replies. */
import { useState } from "react";
import { api } from "../api/client";
import type { SupportMessage } from "../store/support";
import { Card, ErrorText, Table, when, why, useLoad } from "./common";

export interface Thread { user_id: string; email: string; name: string; phone: string | null; waiting: boolean; with_staff: boolean; at: string; last: string }
export interface Threads { waiting: number; threads: Thread[] }

export default function Support({ writer }: { writer: boolean }) {
  const [onlyWaiting, setOnlyWaiting] = useState(true);
  const [open, setOpen] = useState<string | null>(null);
  const list = useLoad<Threads>(`/api/v1/admin/support?waiting=${onlyWaiting}`, 5000);
  const chosen = list.data?.threads.find((t) => t.user_id === open);

  return (
    <div className="space-y-3">
      <Card title="Support chat" actions={
        <span className="flex gap-2">
          {([[true, `Waiting (${list.data?.waiting ?? 0})`], [false, "All"]] as const).map(([v, name]) => (
            <button key={name} className={`btn ${onlyWaiting === v ? "border-accent" : ""}`} aria-pressed={onlyWaiting === v} onClick={() => setOnlyWaiting(v)}>{name}</button>
          ))}
        </span>
      }>
        <ErrorText text={list.error} />
        <Table label="Conversations" head={["Client", "Name", "Mobile", "Last message", "Time (UTC)", "State", ""]} empty={list.data?.threads.length === 0}>
          {list.data?.threads.map((t) => (
            <tr key={t.user_id} className={t.user_id === open ? "bg-raised" : "hover:bg-raised/60"}>
              <td className="td">{t.email}</td><td className="td">{t.name}</td><td className="td">{t.phone ?? "—"}</td>
              <td className="td max-w-[22rem] truncate">{t.last}</td><td className="td">{when(t.at)}</td>
              <td className={`td ${t.waiting ? "font-semibold text-warn" : "text-muted"}`}>{t.waiting ? "Waiting for you" : t.with_staff ? "Replied" : "Assistant"}</td>
              <td className="td"><button className="btn py-0" aria-label={`Open chat of ${t.email}`} onClick={() => setOpen(t.user_id)}>Open</button></td>
            </tr>
          ))}
        </Table>
      </Card>
      {open && <Chat key={open} userId={open} title={chosen?.email ?? "Client"} writer={writer} onChanged={list.reload} />}
    </div>
  );
}

function Chat({ userId, title, writer, onChanged }: { userId: string; title: string; writer: boolean; onChanged(): void }) {
  const [email] = useState(title); // the row leaves the waiting list once answered
  const one = useLoad<{ with_staff: boolean; messages: SupportMessage[] }>(`/api/v1/admin/support/${userId}`, 5000);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const run = async (path: "reply" | "close", body?: unknown) => {
    setBusy(true);
    setError("");
    try {
      await api.post(`/api/v1/admin/support/${userId}/${path}`, body);
      setText("");
      one.reload();
      onChanged();
    } catch (e) {
      setError(why(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card title={`Chat with ${email}`} actions={
      <button className="btn" disabled={!writer || busy || !one.data?.with_staff} onClick={() => void run("close")}>Close conversation</button>
    }>
      <ErrorText text={one.error || error} />
      <ul className="max-h-80 space-y-2 overflow-auto p-1" aria-label="Messages">
        {one.data?.messages.map((m) => (
          <li key={m.id} className={m.sender === "STAFF" ? "text-right" : ""}>
            <span className="text-[10px] text-muted">{m.sender === "CLIENT" ? "Client" : m.sender === "BOT" ? "Assistant" : "Team"} · {when(m.at)}</span>
            <p className={`inline-block max-w-[80%] whitespace-pre-wrap break-words rounded-lg border border-line px-3 py-1.5 text-left ${m.sender === "CLIENT" ? "bg-raised" : ""}`}>{m.body}</p>
          </li>
        ))}
      </ul>
      <form className="mt-2 flex gap-2" onSubmit={(e) => { e.preventDefault(); if (text.trim()) void run("reply", { body: text.trim() }); }}>
        <textarea className="field flex-1" rows={2} aria-label="Reply" placeholder={writer ? "Write your reply…" : "Read only"} maxLength={2000}
          disabled={!writer} value={text} onChange={(e) => setText(e.target.value)} />
        <button className="btn-primary px-4" disabled={!writer || busy || !text.trim()}>Send reply</button>
      </form>
    </Card>
  );
}
