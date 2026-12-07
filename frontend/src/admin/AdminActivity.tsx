/* Everything the sub-brokers (ADMIN users) did: funds added, brokerage changed, IDs created, passwords set.
 * A SUPERADMIN sees every admin, or picks one; an ADMIN sees only their own actions. */
import { useState } from "react";
import { Card, ErrorText, Table, useLoad, when } from "./common";

interface Act {
  id: number; at: string; admin: string; admin_name: string; action: string; entity_type: string; entity_id: string | null;
  before: unknown; after: unknown; ip: string | null;
}
interface AdminRow { id: string; email: string; name: string; clients: number }

const LABELS: Record<string, string> = {
  "money.deposit": "Added funds (deposit)", "money.withdraw": "Withdrew funds", "money.credit_in": "Added credit",
  "money.credit_out": "Removed credit", "money.adjust_add": "Balance adjustment (+)", "money.adjust_remove": "Balance adjustment (−)",
  "money.reverse": "Reversed a money entry", "account.update": "Changed account (brokerage, leverage, status)",
  "user.create_id": "Created a client ID", "user.new_activation_code": "Made a new activation code",
  "user.set_password": "Set a client's password", "user.update": "Edited a client", "position.force_close": "Closed a client's trade",
  "support.reply": "Replied in support", "support.close": "Handed a chat back to the bot",
};

export default function AdminActivity({ boss }: { boss: boolean }) {
  const [admin, setAdmin] = useState("");
  const admins = useLoad<AdminRow[]>(boss ? "/api/v1/admin/admins" : null);
  const list = useLoad<Act[]>(`/api/v1/admin/activity?limit=300${admin ? `&admin_id=${admin}` : ""}`);
  const show = (v: unknown) => (v ? JSON.stringify(v) : "—");
  return (
    <Card title={boss ? "Admin activity (latest 300)" : "My activity (latest 300)"} actions={
      <span className="flex gap-2">
        {boss && (
          <select className="field w-auto" aria-label="Admin" value={admin} onChange={(e) => setAdmin(e.target.value)}>
            <option value="">All admins</option>
            {admins.data?.map((a) => <option key={a.id} value={a.id}>{a.name} · {a.email} ({a.clients} clients)</option>)}
          </select>
        )}
        <button className="btn" onClick={list.reload}>Refresh</button>
      </span>
    }>
      <ErrorText text={list.error || admins.error} />
      <div className="max-h-[70vh] overflow-auto">
        <Table label="Admin activity" head={["Time (UTC)", "Admin", "What", "On", "Before", "Details", "IP"]} empty={list.data?.length === 0}>
          {list.data?.map((a) => (
            <tr key={a.id} className="border-b border-line/50">
              <td className="td whitespace-nowrap">{when(a.at)}</td><td className="td">{a.admin_name} <span className="text-muted">{a.admin}</span></td>
              <td className="td">{LABELS[a.action.toLowerCase()] ?? a.action}</td>
              <td className="td">{a.entity_type} {a.entity_id}</td>
              <td className="td max-w-xs truncate text-muted" title={show(a.before)}>{show(a.before)}</td>
              <td className="td max-w-md truncate" title={show(a.after)}>{show(a.after)}</td>
              <td className="td text-muted">{a.ip ?? "—"}</td>
            </tr>
          ))}
        </Table>
      </div>
    </Card>
  );
}
