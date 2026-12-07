/* Back office: IDs created by staff for clients. The client gets the ID and a one-time activation code,
 * then sets their own password at "Activate ID" on the sign-in page. */
import { useState } from "react";
import { api } from "../api/client";
import { Modal } from "../components/ui";
import { ErrorText, Table, useLoad, when, why } from "./common";

interface IdRow {
  user_id: string; client_id: number; full_name: string; phone: string | null; email: string | null; created_at: string;
  created_by: string | null; activated_at: string | null; waiting: boolean; code_expired: boolean; accounts: number;
}
interface Created extends IdRow { activation_code: string }

export default function AdminIds({ writer, boss }: { writer: boolean; boss: boolean }) {
  const list = useLoad<IdRow[]>("/api/v1/admin/client-ids");
  const [open, setOpen] = useState(false);
  const [shown, setShown] = useState<Created | null>(null);
  const [error, setError] = useState("");
  const newCode = async (r: IdRow) => {
    setError("");
    try { setShown(await api.post<Created>(`/api/v1/admin/client-ids/${r.user_id}/new-code`, {})); list.reload(); }
    catch (e) { setError(why(e)); }
  };
  return (
    <>
      <div className="mb-2 flex items-center justify-between">
        <p className="text-muted">IDs you created. The client activates the ID with the code and chooses a password. {list.data ? `${list.data.length} IDs` : ""}</p>
        <button className="btn-primary" disabled={!writer} onClick={() => setOpen(true)}>Create ID</button>
      </div>
      <ErrorText text={list.error || error} />
      <div className="max-h-72 overflow-auto">
        <Table label="Admin created IDs" head={["Client ID", "Name", "Mobile", "Email", "Created", "By", "Status", "Accounts", ""]} empty={list.data?.length === 0}>
          {list.data?.map((r) => (
            <tr key={r.user_id} className="hover:bg-raised/60">
              <td className="td font-mono font-semibold">{r.client_id}</td><td className="td">{r.full_name}</td>
              <td className="td">{r.phone ?? "—"}</td><td className="td">{r.email ?? "—"}</td>
              <td className="td">{when(r.created_at)}</td><td className="td">{r.created_by ?? "—"}</td>
              <td className="td">{r.waiting ? (r.code_expired ? <span className="text-warn">Code expired</span> : <span className="text-warn">Waiting for client</span>) : <span className="text-up">Activated {when(r.activated_at ?? "")}</span>}</td>
              <td className="td">{r.accounts}</td>
              <td className="td">{r.waiting && <button className="btn py-0" disabled={!writer} onClick={() => void newCode(r)}>New code</button>}</td>
            </tr>
          ))}
        </Table>
      </div>
      {open && <CreateModal boss={boss} onClose={() => setOpen(false)} onCreated={(c) => { setOpen(false); setShown(c); list.reload(); }} />}
      {shown && <CodeModal c={shown} onClose={() => setShown(null)} />}
    </>
  );
}

function CreateModal({ boss, onClose, onCreated }: { boss: boolean; onClose(): void; onCreated(c: Created): void }) {
  const brokers = useLoad<{ id: string; email: string; name: string }[]>(boss ? "/api/v1/admin/admins" : null);
  const [owner, setOwner] = useState("");
  const [name, setName] = useState("");
  const [phone, setPhone] = useState("");
  const [email, setEmail] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const save = async () => {
    setBusy(true);
    setError("");
    try {
      onCreated(await api.post<Created>("/api/v1/admin/client-ids", {
        full_name: name, ...(phone.trim() ? { phone: phone.trim() } : {}), ...(email.trim() ? { email: email.trim() } : {}), ...(owner ? { owner_admin_id: owner } : {}),
      }));
    } catch (e) { setError(why(e)); setBusy(false); }
  };
  return (
    <Modal title="Create client ID" onClose={onClose}>
      <label className="mb-2 block">Client name<input className="field mt-1 w-full" value={name} onChange={(e) => setName(e.target.value)} autoFocus /></label>
      <label className="mb-2 block">Mobile (optional)<input className="field mt-1 w-full" value={phone} onChange={(e) => setPhone(e.target.value)} placeholder="+971 50 123 4567" /></label>
      <label className="mb-2 block">Email (optional)<input className="field mt-1 w-full" type="email" value={email} onChange={(e) => setEmail(e.target.value)} /></label>
      {boss && (
        <label className="mb-2 block">Belongs to admin (optional)
          <select className="field mt-1 w-full" value={owner} onChange={(e) => setOwner(e.target.value)}>
            <option value="">Company client (no admin)</option>
            {brokers.data?.map((b) => <option key={b.id} value={b.id}>{b.name} · {b.email}</option>)}
          </select>
        </label>
      )}
      <p className="mb-2 text-muted">A new client ID and a one-time activation code are made. Give both to the client.</p>
      <ErrorText text={error} />
      <button className="btn-primary w-full" disabled={busy || !name.trim()} onClick={() => void save()}>Create ID</button>
    </Modal>
  );
}

function CodeModal({ c, onClose }: { c: Created; onClose(): void }) {
  const text = `Your Pred X ID: ${c.client_id}\nActivation code: ${c.activation_code}\nOpen ${window.location.origin}, press "Activate ID", enter these and choose your password. The code works for 14 days.`;
  const [done, setDone] = useState(false);
  return (
    <Modal title={`ID ${c.client_id} for ${c.full_name}`} onClose={onClose}>
      <p className="mb-2 text-warn">The activation code is shown only now. Copy it and send it to the client.</p>
      <pre className="mb-3 select-all whitespace-pre-wrap rounded border border-line bg-bg p-2 font-sans">{text}</pre>
      <button className="btn-primary w-full" onClick={() => { navigator.clipboard.writeText(text).then(() => setDone(true)).catch(() => setDone(false)); }}>
        {done ? "Copied" : "Copy message"}
      </button>
    </Modal>
  );
}
