/* The chat button of the top bar and the chat window it opens. */
import { useEffect, useRef, useState } from "react";
import { useSupport } from "../store/support";
import { Icon } from "./Icon";
import Logo from "./Logo";

const WHO = { CLIENT: "You", BOT: "Pred X Assistant", STAFF: "Support team" };
const time = (iso: string) => new Date(iso).toISOString().slice(5, 16).replace("T", " ");

export function ChatButton() {
  const open = useSupport((s) => s.open);
  const unread = useSupport((s) => s.chat?.unread ?? 0);
  return (
    <button className="relative flex h-9 w-9 items-center justify-center rounded-full hover:bg-raised" aria-expanded={open}
      aria-label={`Support chat, ${unread} unread`} title="Support chat" onClick={() => useSupport.getState().setOpen(!open)}>
      <Icon name="chat" size={20} />
      {unread > 0 && <span className="absolute -right-1.5 -top-1.5 rounded-full bg-sell px-1 text-[10px] font-bold leading-4 text-white">{unread}</span>}
    </button>
  );
}

/** Placed once for a signed-in user: it also watches for the team's replies while closed. */
export function SupportChat() {
  const { open, chat, error, busy, load, send, person, clear, reset, setOpen } = useSupport();
  const [text, setText] = useState("");
  const [asking, setAsking] = useState(false); // "clear the chat?"
  const end = useRef<HTMLDivElement>(null);
  const last = chat?.messages[chat.messages.length - 1]?.id;

  useEffect(() => () => reset(), [reset]); // signing out forgets the conversation
  useEffect(() => {
    let alive = true;
    let timer: ReturnType<typeof setTimeout>;
    const run = () => void load().finally(() => { if (alive) timer = setTimeout(run, open ? 5000 : 30_000); });
    run();
    return () => { alive = false; clearTimeout(timer); };
  }, [open, load]);
  useEffect(() => { end.current?.scrollIntoView?.({ block: "end" }); }, [open, last]);

  if (!open) return null;
  const submit = async (value: string) => {
    if (value.trim() && (await send(value.trim()))) setText("");
  };

  return (
    <section role="dialog" aria-label="Support chat"
      className="fixed inset-x-2 bottom-2 top-16 z-40 flex flex-col overflow-hidden rounded-2xl border border-line bg-panel shadow-2xl sm:inset-x-auto sm:right-3 sm:top-auto sm:h-[32rem] sm:max-h-[80vh] sm:w-96">
      <div className="flex items-center gap-3 bg-accent px-4 py-3 text-white">
        <Logo height={22} surface="dark" />
        <div className="min-w-0 flex-1">
          <b className="block text-sm">Support</b>
          <span className="text-[11px] opacity-90">{chat?.waiting ? "Waiting for our team" : chat?.with_staff ? "Chatting with our team" : "Assistant answers at once"}</span>
        </div>
        <button className="rounded p-1.5 hover:bg-white/15 disabled:opacity-40" aria-label="Clear chat" title="Clear chat"
          aria-expanded={asking} disabled={!chat?.messages.length} onClick={() => setAsking(!asking)}><Icon name="trash" size={18} /></button>
        <button className="px-2 text-lg" aria-label="Close chat" onClick={() => { setAsking(false); setOpen(false); }}>✕</button>
      </div>

      {asking && !!chat?.messages.length && (
        <div role="alertdialog" aria-label="Clear chat" className="flex flex-wrap items-center gap-2 border-b border-line bg-raised px-3 py-2">
          <span className="min-w-0 flex-1">Clear this chat? {chat.waiting ? "Your question stays with our team and their reply will still appear." : "Our team keeps a record."}</span>
          <button className="btn" onClick={() => setAsking(false)}>Cancel</button>
          <button className="rounded bg-sell px-3 py-1 font-semibold text-white disabled:opacity-40" disabled={busy}
            onClick={() => void clear().then((ok) => ok && setAsking(false))}>Clear chat</button>
        </div>
      )}

      <div className="min-h-0 flex-1 space-y-3 overflow-auto bg-bg p-3 text-[13px]" role="log" aria-live="polite">
        <Bubble who="Pred X Assistant" mine={false}>Hello! Ask me about deposits, your wallet, withdrawals, accounts or trading. Never share your password or codes.</Bubble>
        {chat?.messages.map((m) => (
          <Bubble key={m.id} who={`${WHO[m.sender]} · ${time(m.at)}`} mine={m.sender === "CLIENT"}>{m.body}</Bubble>
        ))}
        <div ref={end} />
      </div>

      {error && <p role="alert" className="px-3 pt-2 text-down">{error}</p>}
      {!chat?.with_staff && (
        <div className="flex gap-1.5 overflow-x-auto px-3 pt-2">
          {chat?.questions.map((q) => (
            <button key={q} className="shrink-0 whitespace-nowrap rounded-full border border-accent/50 px-3 py-1 text-accent hover:bg-accent/10" disabled={busy}
              onClick={() => void send(q)}>{q}</button>
          ))}
          <button className="shrink-0 whitespace-nowrap rounded-full bg-accent px-3 py-1 font-semibold text-white" disabled={busy} onClick={() => void person()}>Talk to our team</button>
        </div>
      )}
      <form className="flex gap-2 p-3" onSubmit={(e) => { e.preventDefault(); void submit(text); }}>
        <input className="field flex-1 py-2 text-[13px]" aria-label="Your message" placeholder="Type your question…" maxLength={1000}
          autoComplete="off" value={text} onChange={(e) => setText(e.target.value)} />
        <button className="btn-primary px-4" disabled={busy || !text.trim()}>Send</button>
      </form>
    </section>
  );
}

function Bubble({ who, mine, children }: { who: string; mine: boolean; children: React.ReactNode }) {
  return (
    <div className={`flex flex-col ${mine ? "items-end" : "items-start"}`}>
      <span className="mb-0.5 text-[10px] text-muted">{who}</span>
      <p className={`max-w-[85%] whitespace-pre-wrap break-words rounded-2xl px-3 py-2 ${mine ? "rounded-br-sm bg-accent text-white" : "rounded-bl-sm border border-line bg-panel"}`}>{children}</p>
    </div>
  );
}
