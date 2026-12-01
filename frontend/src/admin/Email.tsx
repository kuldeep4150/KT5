/* Back office: the sender of the website's emails and the sign-up codes. The email service's key
 * is not shown or typed here: it is set on the web server. */
import { useState } from "react";
import { api } from "../api/client";
import { Card, ErrorText, why, useLoad } from "./common";

interface Settings { key_set: boolean; from_email: string | null; from_name: string; codes_on: boolean; source: string; active: boolean }

export default function Email({ boss }: { boss: boolean }) {
  const current = useLoad<Settings>("/api/v1/admin/email");
  if (!current.data) return <Card title="Email"><ErrorText text={current.error} />{!current.error && <p className="text-muted">Loading…</p>}</Card>;
  return <Form key={`${current.data.source}-${current.data.from_email}`} saved={current.data} boss={boss} reload={current.reload} />;
}

function Form({ saved, boss, reload }: { saved: Settings; boss: boolean; reload(): void }) {
  const [email, setEmail] = useState(saved.from_email ?? "");
  const [name, setName] = useState(saved.from_name);
  const [on, setOn] = useState(saved.source === "none" ? false : saved.codes_on);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [done, setDone] = useState("");
  const valid = /^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email.trim()) && !!name.trim() && !/[<>"]/.test(name);
  const changed = email.trim() !== (saved.from_email ?? "") || name.trim() !== saved.from_name || on !== (saved.source === "none" ? false : saved.codes_on);

  const run = async (work: () => Promise<string>) => {
    setBusy(true);
    setError("");
    setDone("");
    try {
      setDone(await work());
    } catch (e) {
      setError(why(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card title="Email codes for new clients">
      <div className="max-w-xl space-y-3 p-1">
        <p>Codes are <b className={saved.active ? "text-up" : "text-warn"}>{saved.active ? "ON" : "OFF"}</b>.
          {" "}Email service key: <b className={saved.key_set ? "text-up" : "text-warn"}>{saved.key_set ? "set" : "not set"}</b>.</p>
        {!saved.key_set && <p className="text-warn">Add KT5_EMAIL_API_KEY in the web server's settings (Render → kt5-web → Environment). Without it nothing can be sent.</p>}
        {!boss && <p className="text-muted">Only a super administrator can change these.</p>}
        <label className="block"><span className="mb-1 block text-muted">Sender email (verified in your email service)</span>
          <input className="field" type="email" disabled={!boss} value={email} maxLength={320} onChange={(e) => { setEmail(e.target.value); setDone(""); }} />
        </label>
        <label className="block"><span className="mb-1 block text-muted">Sender name (clients see this)</span>
          <input className="field" disabled={!boss} value={name} maxLength={80} onChange={(e) => { setName(e.target.value); setDone(""); }} />
        </label>
        <label className="flex gap-2"><input type="checkbox" disabled={!boss} checked={on} onChange={(e) => { setOn(e.target.checked); setDone(""); }} />
          <span>Ask new clients to confirm a code sent to their email before they can sign in. Send a test first.</span>
        </label>
        <ErrorText text={error} />
        {done && <p role="status" className="text-up">{done}</p>}
        <div className="flex gap-2">
          <button className="btn-primary" disabled={!boss || busy || !valid || !changed}
            onClick={() => void run(async () => {
              await api.put("/api/v1/admin/email", { from_email: email.trim(), from_name: name.trim(), codes_on: on });
              reload();
              return "Saved";
            })}>Save</button>
          <button className="btn" disabled={!boss || busy || changed || !saved.from_email} title={changed ? "Save first" : ""}
            onClick={() => void run(async () => {
              const r = await api.post<{ sent_to: string }>("/api/v1/admin/email/test");
              return `Test email sent to ${r.sent_to}. Check the inbox and the spam folder.`;
            })}>Send test email to me</button>
        </div>
      </div>
    </Card>
  );
}
