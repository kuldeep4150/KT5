import { useMemo, useState } from "react";
import { api, ApiError } from "../api/client";
import { Modal } from "../components/ui";
import { cashText } from "../lib/currency";
import { newRequestId, signClass } from "../lib/num";
import AdminIds from "./AdminIds";
import { Card, Confirm, ErrorText, FormFields, Table, when, why, useLoad } from "./common";
import { diff, MONEY_UNKNOWN, outcomeUnknown, toValues, type Field } from "./forms";

interface Row { login: number; email: string; name: string; group: string; currency: string; balance: string; credit: string; status: string; trade_allowed: boolean; margin_call: boolean; referred_by: string | null; referred_by_code: string | null; referred_by_client_id: number | null }
interface Detail {
  login: number; currency: string; group: string; leverage: number; max_leverage: number; status: string; trade_allowed: boolean; own_account: boolean;
  commission_per_lot: string | null; group_commission_per_lot: string;
  owner: { id: string; email: string; name: string; status: string; kyc: string };
  state: { balance: string; credit: string; equity: string; margin: string; free_margin: string; margin_level: string | null; floating: string; complete: boolean };
  positions: { ticket: number; symbol: string; side: string; volume: string; price_open: string; profit: string | null }[];
  ledger: { entry_id: number; at: string; type: string; ledger: string; amount: string; description: string; reversed: boolean; reversible: boolean }[];
}
interface UserRow { id: string; email: string; full_name: string; phone: string | null; email_pending: boolean; role: string; status: string; kyc_status: string; accounts: number; referral_code: string | null; referred_by_email: string | null; referred_by_name: string | null; referred_by_code: string | null; referred_count: number; client_id: number | null; owner_admin_id: string | null; owner_email: string | null }

export default function Clients({ writer, role }: { writer: boolean; role: string }) {
  const [view, setView] = useState<"accounts" | "users" | "ids">("accounts");
  const [q, setQ] = useState("");
  const [login, setLogin] = useState<number | null>(null);
  const [user, setUser] = useState<UserRow | null>(null);
  const accounts = useLoad<Row[]>(view === "accounts" ? `/api/v1/admin/accounts?q=${encodeURIComponent(q)}` : null);
  const users = useLoad<{ items: UserRow[]; total: number }>(view === "users" ? `/api/v1/admin/users?limit=100${q ? `&q=${encodeURIComponent(q)}` : ""}` : null);
  return (
    <div className="space-y-3">
      <Card title="Clients" actions={
        <span className="flex gap-2">
          {(["accounts", "users", "ids"] as const).map((v) => (
            <button key={v} className={`btn ${view === v ? "border-buy" : ""}`} aria-pressed={view === v} onClick={() => setView(v)}>
              {v === "ids" ? "Admin Created IDs" : v === "accounts" ? "Accounts" : "Users"}
            </button>
          ))}
          <input className="field w-56" aria-label="Search" placeholder="Search email, name, account, referral code…" value={q} onChange={(e) => setQ(e.target.value)} />
        </span>
      }>
        <ErrorText text={accounts.error || users.error} />
        {view === "ids" ? <AdminIds writer={writer} boss={role === "SUPERADMIN"} /> : <div className="max-h-72 overflow-auto">
          {view === "accounts" ? (
            <Table label="Accounts" head={["Account", "Name", "Client", "Referred by", "Group", "Balance", "Credit", "Status", ""]} empty={accounts.data?.length === 0}>
              {accounts.data?.map((a) => (
                <tr key={a.login} className={a.login === login ? "bg-raised" : "hover:bg-raised/60"}>
                  <td className="td">{a.login}</td><td className="td">{a.name}</td><td className="td">{a.email}</td>
                  <td className="td">{a.referred_by ? `${a.referred_by} (${a.referred_by_client_id ?? a.referred_by_code})` : "—"}</td><td className="td">{a.group}</td>
                  <td className="td">{cashText(a.balance, a.currency, true)} INR</td><td className="td">{cashText(a.credit, a.currency, true)}</td>
                  <td className="td">{a.status}{a.trade_allowed ? "" : " · no trading"}{a.margin_call ? " · MARGIN CALL" : ""}</td>
                  <td className="td"><button className="btn py-0" aria-label={`Open account ${a.login}`} onClick={() => setLogin(a.login)}>Open</button></td>
                </tr>
              ))}
            </Table>
          ) : (
            <Table label="Users" head={["Client ID", "Admin", "Email", "Name", "Mobile", "Referral code", "Referred by", "Referred", "Role", "Status", "KYC", "Accounts", ""]} empty={users.data?.items.length === 0}>
              {users.data?.items.map((u) => (
                <tr key={u.id} className="hover:bg-raised/60">
                  <td className="td font-mono">{u.client_id ?? "—"}</td><td className="td">{u.owner_email ?? "Company"}</td><td className="td">{u.email}{u.email_pending && <span className="text-warn"> · email not confirmed</span>}</td><td className="td">{u.full_name}</td>
                  <td className="td">{u.phone ?? "—"}</td><td className="td font-mono">{u.referral_code ?? "—"}</td>
                  <td className="td">{u.referred_by_email ? `${u.referred_by_name} · ${u.referred_by_email} (${u.referred_by_code})` : "—"}</td>
                  <td className="td">{u.referred_count}</td><td className="td">{u.role}</td><td className="td">{u.status}</td>
                  <td className="td">{u.kyc_status}</td><td className="td">{u.accounts}</td>
                  <td className="td"><button className="btn py-0" disabled={!writer} aria-label={`Edit user ${u.email}`} onClick={() => setUser(u)}>Edit</button></td>
                </tr>
              ))}
            </Table>
          )}
        </div>}
      </Card>
      {view === "accounts" && login !== null && <Account key={login} login={login} writer={writer} onChanged={accounts.reload} />}
      {user && <UserEditor user={user} role={role} onClose={() => setUser(null)} onSaved={users.reload} />}
    </div>
  );
}

function UserEditor({ user, role, onClose, onSaved }: { user: UserRow; role: string; onClose(): void; onSaved(): void }) {
  const roles = role === "SUPERADMIN" ? ["CLIENT", "DEALER", "RISK_MANAGER", "ADMIN", "SUPERADMIN"] : ["CLIENT", "DEALER", "RISK_MANAGER"];
  const fields: Field[] = [
    { key: "status", label: "Status", type: "select", options: ["PENDING", "ACTIVE", "SUSPENDED", "CLOSED"] },
    { key: "kyc_status", label: "KYC", type: "select", options: ["NONE", "PENDING", "APPROVED", "REJECTED"] },
    { key: "role", label: "Role", type: "select", options: roles.includes(user.role) ? roles : [...roles, user.role] },
    { key: "full_name", label: "Full name", type: "text" },
  ];
  const [values, setValues] = useState(() => toValues(fields, user as unknown as Record<string, unknown>));
  const [error, setError] = useState("");
  const brokers = useLoad<{ id: string; email: string; name: string }[]>(role === "SUPERADMIN" ? "/api/v1/admin/admins" : null);
  const [owner, setOwner] = useState(user.owner_admin_id ?? "");
  const [ownerNote, setOwnerNote] = useState("");
  const moveClient = async () => {
    setOwnerNote("");
    try {
      await api.patch(`/api/v1/admin/users/${user.id}`, { owner_admin_id: owner || null });
      setOwnerNote("Saved.");
      onSaved();
    } catch (e) { setOwnerNote(why(e)); }
  };
  const [pw, setPw] = useState("");
  const [pwNote, setPwNote] = useState("");
  const { changes, errors } = diff(fields, user as unknown as Record<string, unknown>, values);
  const setPassword = async () => {
    setPwNote("");
    try {
      await api.post(`/api/v1/admin/users/${user.id}/set-password`, { password: pw });
      setPw("");
      setPwNote("Password changed. The client is signed out everywhere and can sign in with the new one.");
    } catch (e) { setPwNote(why(e)); }
  };
  const save = async () => {
    try {
      await api.patch(`/api/v1/admin/users/${user.id}`, changes);
      onSaved();
      onClose();
    } catch (e) { setError(why(e)); }
  };
  return (
    <Modal title={`User ${user.email}`} onClose={onClose}>
      <FormFields fields={fields} values={values} onChange={setValues} />
      <p className="my-2 text-muted">Suspending or closing a user signs them out immediately.</p>
      <ErrorText text={error || errors[0] || ""} />
      <button className="btn-primary w-full" disabled={!Object.keys(changes).length || errors.length > 0} onClick={save}>Save changes</button>
      {role === "SUPERADMIN" && (
        <div className="mt-3 border-t border-line pt-3">
          <p className="mb-1 font-semibold">Belongs to admin</p>
          <div className="flex gap-2">
            <select className="field flex-1" aria-label="Admin" value={owner} onChange={(e) => { setOwner(e.target.value); setOwnerNote(""); }}>
              <option value="">Company client (no admin)</option>
              {brokers.data?.map((b) => <option key={b.id} value={b.id}>{b.name} · {b.email}</option>)}
            </select>
            <button className="btn" disabled={owner === (user.owner_admin_id ?? "")} onClick={() => void moveClient()}>Save</button>
          </div>
          {ownerNote && <p className="mt-1 text-muted">{ownerNote}</p>}
        </div>
      )}
      <div className="mt-3 border-t border-line pt-3">
        <p className="mb-1 font-semibold">Set a new password</p>
        <div className="flex gap-2">
          <input className="field flex-1" aria-label="New password" placeholder="New password (at least 5 characters)" value={pw}
            onChange={(e) => { setPw(e.target.value); setPwNote(""); }} autoComplete="off" />
          <button className="btn" disabled={pw.length < 5} onClick={() => void setPassword()}>Set password</button>
        </div>
        {pwNote && <p className="mt-1 text-muted">{pwNote}</p>}
      </div>
    </Modal>
  );
}

const OPS = [
  ["deposit", "Deposit (INR)"], ["withdraw", "Withdraw (INR)"], ["credit_in", "Add credit"], ["credit_out", "Remove credit"],
  ["adjust_add", "Adjustment: add to balance"], ["adjust_remove", "Adjustment: remove from balance"],
] as const;

function Account({ login, writer, onChanged }: { login: number; writer: boolean; onChanged(): void }) {
  const { data: a, error, reload } = useLoad<Detail>(`/api/v1/admin/accounts/${login}`, 5000);
  const [op, setOp] = useState<string>("deposit");
  const [amount, setAmount] = useState("");
  const [comment, setComment] = useState("");
  const [sent, setSent] = useState(0); // a new request id after each success
  // the SAME id is re-sent if the same instruction is retried, so it can't post twice
  const requestId = useMemo(() => newRequestId(), [op, amount, comment, sent]);
  const [ask, setAsk] = useState<null | { title: string; lines: string[]; warning?: string; run(): Promise<string> }>(null);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState({ ok: "", err: "" });
  const [leverage, setLeverage] = useState("");
  const [fee, setFee] = useState("");

  const run = async () => {
    if (!ask) return;
    setBusy(true);
    try {
      setResult({ ok: await ask.run(), err: "" });
    } catch (e) {
      setResult({ ok: "", err: why(e) });
    } finally {
      setBusy(false);
      setAsk(null);
      reload();
      onChanged();
    }
  };
  if (!a) return <Card title={`Account ${login}`}><ErrorText text={error} /><p className="p-2 text-muted">Loading…</p></Card>;
  const can = writer && !a.own_account;
  const usd = op === "deposit" || op === "withdraw";
  const sendAmount = a.currency === "USC" && !usd ? amount : (Number(amount) / 100).toFixed(2); // rupees typed; 1 INR = 1 USC, 100 INR = 1 USD
  const valid = /^\d{1,12}$/.test(amount) && Number(amount) > 0 && comment.trim().length >= 3;
  const label = OPS.find(([k]) => k === op)![1];

  const withComment = (title: string, path: string, done: string, warning?: string) => {
    if (comment.trim().length < 3) return setResult({ ok: "", err: "Write a comment (reason) first." });
    setAsk({ title, lines: [`Account ${login} — ${a.owner.email}`, `Reason: ${comment.trim()}`], warning,
      run: async () => { await api.post(path, { comment: comment.trim() }); return done; } });
  };

  return (
    <Card title={`Account ${login} · ${a.group} · ${a.owner.email}`} actions={<span className="text-muted">{a.owner.name} · KYC {a.owner.kyc} · user {a.owner.status}</span>}>
      <div className="mb-2 flex flex-wrap gap-4">
        {([["Balance", a.state.balance], ["Credit", a.state.credit], ["Equity", a.state.equity], ["Margin", a.state.margin], ["Free margin", a.state.free_margin]] as const).map(([k, v]) => (
          <span key={k}><span className="text-muted">{k} </span><b>{cashText(v, a.currency, true)}</b></span>
        ))}
        <span><span className="text-muted">Level </span><b>{a.state.margin_level ? `${a.state.margin_level}%` : "—"}</b></span>
        <span>INR</span>
        {!a.state.complete && <span className="text-warn">partial: some positions have no price</span>}
      </div>
      <ErrorText text={result.err} />
      <ErrorText text={error} />
      {result.ok && <p role="status" className="p-1 text-up">{result.ok}</p>}
      {a.own_account && <p className="p-1 text-warn">This is your own account: another administrator has to operate on it.</p>}

      {writer && (
        <div className="mb-3 grid gap-2 rounded border border-line bg-bg p-2 md:grid-cols-[14rem_8rem_1fr_auto]">
          <select className="field" aria-label="Operation" value={op} onChange={(e) => setOp(e.target.value)}>
            {OPS.map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
          <input className="field" aria-label="Amount" placeholder="Amount (INR, whole rupees)" inputMode="decimal" value={amount} onChange={(e) => setAmount(e.target.value.trim())} />
          <input className="field" aria-label="Comment" placeholder="Comment (required, goes to the audit log)" maxLength={180} value={comment} onChange={(e) => setComment(e.target.value)} />
          <button className="btn-primary" disabled={!can || !valid}
            onClick={() => setAsk({
              title: `Confirm: ${label}`,
              lines: [`Account ${login} — ${a.owner.email}`, `${label}: ${amount} INR`,
                `Comment: ${comment.trim()}`],
              warning: op === "adjust_remove" || op === "credit_out" ? "Reducing funds can push open positions into margin call or stop-out." : undefined,
              run: async () => {
                const r = await api.post<{ balance: string; credit: string; created: boolean }>(`/api/v1/admin/accounts/${login}/money`,
                  { operation: op, amount: sendAmount, comment: comment.trim(), request_id: requestId })
                  .catch((e) => { throw e instanceof ApiError && outcomeUnknown(e.status) ? new ApiError(e.status, "OUTCOME_UNKNOWN", MONEY_UNKNOWN) : e; });
                setAmount(""); setComment(""); setSent((n) => n + 1);
                return `${r.created ? "Posted" : "Already posted"}. Balance ${cashText(r.balance, a.currency, true)}, credit ${cashText(r.credit, a.currency, true)} INR`;
              },
            })}>Review</button>
        </div>
      )}

      {writer && (
        <div className="mb-3 flex flex-wrap items-center gap-2">
          <button className="btn" disabled={!can} onClick={() => setAsk({
            title: a.trade_allowed ? "Disable trading" : "Enable trading", lines: [`Account ${login} — ${a.owner.email}`],
            warning: a.trade_allowed ? "The client can no longer open or close positions. SL/TP and stop-out still work." : undefined,
            run: async () => { await api.patch(`/api/v1/admin/accounts/${login}`, { trade_allowed: !a.trade_allowed }); return "Saved"; },
          })}>{a.trade_allowed ? "Disable trading" : "Enable trading"}</button>
          <input className="field w-28" aria-label="Leverage" placeholder={`1:${a.leverage}`} value={leverage} onChange={(e) => setLeverage(e.target.value.replace(/\D/g, ""))} />
          <button className="btn" disabled={!can || !leverage || Number(leverage) < 1 || Number(leverage) > a.max_leverage} onClick={() => setAsk({
            title: "Change leverage", lines: [`Account ${login}: 1:${a.leverage} → 1:${leverage}`], warning: "Open positions' margin is re-priced within a minute.",
            run: async () => { await api.patch(`/api/v1/admin/accounts/${login}`, { leverage: Number(leverage) }); setLeverage(""); return "Leverage saved"; },
          })}>Set leverage (max {a.max_leverage})</button>
          <span className="ml-3 text-muted">Commission per lot: <b className="text-ink">{a.commission_per_lot ?? `${a.group_commission_per_lot} (group)`}</b></span>
          <input className="field w-28" aria-label="Commission per lot" placeholder={a.currency} inputMode="decimal" value={fee}
            onChange={(e) => setFee(e.target.value.trim())} />
          <button className="btn" disabled={!can || !/^\d{1,5}(\.\d{1,2})?$/.test(fee) || Number(fee) > 10000} onClick={() => setAsk({
            title: "Change commission", lines: [`Account ${login}: ${fee} ${a.currency} per lot, charged when a trade opens`],
            warning: "A symbol with its own commission setting (for example crypto at 0) keeps that setting.",
            run: async () => { await api.patch(`/api/v1/admin/accounts/${login}`, { commission_per_lot: fee }); setFee(""); return "Commission saved"; },
          })}>Set commission</button>
          {a.commission_per_lot !== null && (
            <button className="btn" disabled={!can} onClick={() => setAsk({
              title: "Use the group's commission", lines: [`Account ${login}: back to ${a.group_commission_per_lot} ${a.currency} per lot`],
              run: async () => { await api.patch(`/api/v1/admin/accounts/${login}`, { commission_per_lot: null }); return "Commission saved"; },
            })}>Use group's</button>
          )}
        </div>
      )}

      <Table label="Client positions" head={["Ticket", "Symbol", "Side", "Lots", "Open", "Profit", ""]} empty={a.positions.length === 0}>
        {a.positions.map((p) => (
          <tr key={p.ticket}><td className="td">{p.ticket}</td><td className="td">{p.symbol}</td><td className="td">{p.side}</td><td className="td">{p.volume}</td>
            <td className="td">{p.price_open}</td><td className={`td ${signClass(p.profit)}`}>{cashText(p.profit, a.currency, true)}</td>
            <td className="td"><button className="btn py-0" disabled={!can} aria-label={`Force close ${p.ticket}`}
              onClick={() => withComment(`Force close #${p.ticket}`, `/api/v1/admin/accounts/${login}/positions/${p.ticket}/close`, `Position #${p.ticket} closed`,
                "Closes at the live market price, on the client's behalf.")}>Force close</button></td></tr>
        ))}
      </Table>
      <div className="mt-3 max-h-72 overflow-auto">
        <Table label="Account ledger" head={["Entry", "Time (UTC)", "Type", "Ledger", "Amount", "Description", ""]} empty={a.ledger.length === 0}>
          {a.ledger.map((l, i) => (
            <tr key={`${l.entry_id}-${i}`} className={l.reversed ? "text-muted line-through" : ""}>
              <td className="td">{l.entry_id}</td><td className="td">{when(l.at)}</td><td className="td">{l.type}</td><td className="td">{l.ledger}</td>
              <td className={`td ${signClass(l.amount)}`}>{cashText(l.amount, a.currency, true)}</td><td className="td">{l.description}</td>
              <td className="td">{writer && l.reversible && <button className="btn py-0" disabled={!can} aria-label={`Reverse entry ${l.entry_id}`}
                onClick={() => withComment(`Reverse entry #${l.entry_id}`, `/api/v1/admin/accounts/${login}/ledger/${l.entry_id}/reverse`, `Entry #${l.entry_id} reversed`,
                  "Posts the opposite entry. This can't itself be reversed.")}>Reverse</button>}</td>
            </tr>
          ))}
        </Table>
      </div>
      {ask && <Confirm title={ask.title} lines={ask.lines} warning={ask.warning} busy={busy} onYes={run} onNo={() => setAsk(null)} />}
    </Card>
  );
}
