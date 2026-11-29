import { useState } from "react";
import { Card, ErrorText, Table, when, useLoad } from "./common";

interface BridgeData {
  feed_connected: boolean;
  sources: { id: number; name: string; health: string; heartbeat_age_s: number | null; tick_age_s: number | null; terminal: Record<string, unknown> }[];
  quotes: { symbol: string; status: string; bid: string | null; ask: string | null; age_ms: number | null }[];
  events: { id: number; at: string; source: string; type: string; symbol: string | null; details: unknown }[];
}

const tone = (s: string) => (s === "HEALTHY" || s === "OK" ? "text-up" : s === "SUSPECT" ? "text-warn" : "text-down");
const secs = (v: number | null) => (v === null ? "never" : `${v} s ago`);

export function Bridge() {
  const { data, error } = useLoad<BridgeData>("/api/v1/admin/bridge?limit=100", 2000);
  return (
    <div className="grid gap-3 lg:grid-cols-2">
      <div className="lg:col-span-2">
        <ErrorText text={error} />
        {data && !data.feed_connected && <p role="alert" className="rounded bg-sell/30 p-2 font-bold">The API has no live price subscription: all trading is paused.</p>}
        <Card title="Price bridge">
          <Table label="Bridge sources" head={["Source", "Health", "Heartbeat", "Last tick", "Terminal"]} empty={data?.sources.length === 0}>
            {data?.sources.map((s) => (
              <tr key={s.id}><td className="td">{s.name}</td><td className={`td font-bold ${tone(s.health)}`}>{s.health}</td><td className="td">{secs(s.heartbeat_age_s)}</td>
                <td className="td">{secs(s.tick_age_s)}</td><td className="td text-muted">{[s.terminal.company, s.terminal.server].filter(Boolean).join(" · ") || "—"}</td></tr>
            ))}
          </Table>
        </Card>
      </div>
      <Card title="Raw quotes (before markup)">
        <Table label="Raw quotes" head={["Symbol", "Status", "Bid", "Ask", "Age"]}>
          {data?.quotes.map((q) => (
            <tr key={q.symbol}><td className="td">{q.symbol}</td><td className={`td ${tone(q.status)}`}>{q.status}</td><td className="td">{q.bid ?? "—"}</td>
              <td className="td">{q.ask ?? "—"}</td><td className="td">{q.age_ms === null ? "—" : `${q.age_ms} ms`}</td></tr>
          ))}
        </Table>
      </Card>
      <Card title="Feed events">
        <div className="max-h-96 overflow-auto">
          <Table label="Feed events" head={["Time (UTC)", "Source", "Event", "Symbol", "Details"]} empty={data?.events.length === 0}>
            {data?.events.map((e) => (
              <tr key={e.id}><td className="td">{when(e.at)}</td><td className="td">{e.source}</td><td className="td">{e.type}</td><td className="td">{e.symbol ?? "—"}</td>
                <td className="td max-w-xs truncate text-muted" title={JSON.stringify(e.details)}>{e.details ? JSON.stringify(e.details) : ""}</td></tr>
            ))}
          </Table>
        </div>
      </Card>
    </div>
  );
}

interface Row { id: number; at: string; actor: string; action: string; entity_type: string; entity_id: string | null; before: unknown; after: unknown; ip: string | null }

export function Audit() {
  const [type, setType] = useState("");
  const [id, setId] = useState("");
  const q = new URLSearchParams({ limit: "200", ...(type && { entity_type: type }), ...(id && { entity_id: id }) });
  const { data, error, reload } = useLoad<Row[]>(`/api/v1/admin/audit?${q}`);
  const show = (v: unknown) => (v ? JSON.stringify(v) : "—");
  return (
    <Card title="Audit log (latest 200)" actions={
      <span className="flex gap-2">
        <select className="field w-auto" aria-label="Entity type" value={type} onChange={(e) => setType(e.target.value)}>
          {["", "trading_account", "position", "user", "instrument", "group", "group_symbol", "exposure_limit"].map((t) => <option key={t} value={t}>{t || "All types"}</option>)}
        </select>
        <input className="field w-40" aria-label="Entity id" placeholder="Entity id" value={id} onChange={(e) => setId(e.target.value.trim())} />
        <button className="btn" onClick={reload}>Refresh</button>
      </span>
    }>
      <ErrorText text={error} />
      <Table label="Audit log" head={["Time (UTC)", "Who", "Action", "On", "Before", "After"]} empty={data?.length === 0}>
        {data?.map((a) => (
          <tr key={a.id} className="border-b border-line/50"><td className="td">{when(a.at)}</td><td className="td">{a.actor}</td><td className="td">{a.action}</td>
            <td className="td">{a.entity_type} {a.entity_id}</td>
            <td className="td max-w-xs truncate text-muted" title={show(a.before)}>{show(a.before)}</td>
            <td className="td max-w-md truncate" title={show(a.after)}>{show(a.after)}</td></tr>
        ))}
      </Table>
    </Card>
  );
}
