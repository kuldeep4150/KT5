import { useState } from "react";
import { api } from "../api/client";
import { Modal } from "../components/ui";
import { Card, Confirm, ErrorText, FormFields, Table, why, useLoad } from "./common";
import { all, diff, toValues, type Field, type Values } from "./forms";

type Row = Record<string, any>;
const int = (key: string, label: string, hint?: string): Field => ({ key, label, type: "int", hint });
const dec = (key: string, label: string, nullable = false): Field => ({ key, label, type: "dec", nullable });
const bool = (key: string, label: string): Field => ({ key, label, type: "bool" });
const select = (key: string, label: string, options: string[]): Field => ({ key, label, type: "select", options });

const SYMBOL_FIELDS: Field[] = [
  int("spread_markup_points", "Spread markup (points)"), int("min_spread_points", "Minimum spread (points)"),
  select("trade_mode", "Trade mode", ["FULL", "LONG_ONLY", "CLOSE_ONLY", "DISABLED"]), bool("is_active", "Active"),
  dec("volume_min", "Min qty"), dec("volume_max", "Max qty"), dec("volume_step", "Qty step"), dec("margin_rate", "Margin rate"),
  int("stops_level_points", "Stops level (points)"), int("freeze_level_points", "Freeze level (points)"),
  int("max_deviation_points", "Default max deviation"), select("swap_mode", "Swap mode", ["POINTS", "MONEY_PER_LOT", "DISABLED"]),
  dec("swap_long", "Swap long"), dec("swap_short", "Swap short"), int("triple_swap_day", "Triple swap day (1=Mon, 0 = every night once)"),
  int("stale_after_ms", "Stale after (ms)"), dec("max_tick_jump_pct", "Spike threshold (%)"), int("spike_confirm_ticks", "Spike confirmations"),
  { key: "source_symbol", label: "Feed symbol name", type: "text" }, { key: "description", label: "Description", type: "text" },
];
const GROUP_FIELDS: Field[] = [
  int("default_leverage", "Default leverage"), int("max_leverage", "Max leverage"), dec("margin_call_level", "Margin call level (%)"),
  dec("stop_out_level", "Stop-out level (%)"), dec("commission_per_lot", "Commission per qty (when a trade opens)"),
  bool("negative_balance_protection", "Negative balance protection"), bool("forfeit_credit_on_stop_out", "Forfeit credit when protection applies"),
  int("min_close_seconds", "Client can close a trade after (seconds; 300 = 5 minutes, 0 = no wait)"),
];
const OVERRIDE_FIELDS: Field[] = [
  bool("enabled", "Symbol enabled"), { key: "spread_markup_points", label: "Spread markup (points)", type: "int", nullable: true },
  dec("commission_per_lot", "Commission per qty", true), dec("swap_long", "Swap long", true), dec("swap_short", "Swap short", true),
];

/** Edit a row, show exactly what will change, then save. */
function Editor({ title, fields, row, warning, onSave, onClose, whole = false, extra }: {
  title: string; fields: Field[]; row: Row; warning: string; whole?: boolean; extra?: React.ReactNode;
  onSave(body: Row): Promise<unknown>; onClose(): void;
}) {
  const [values, setValues] = useState<Values>(() => toValues(fields, row));
  const [review, setReview] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const d = diff(fields, row, values);
  const w = all(fields, values);
  const errors = whole ? w.errors : d.errors;
  const nothing = !whole && Object.keys(d.changes).length === 0;
  const save = async () => {
    setBusy(true);
    try {
      await onSave(whole ? w.body : d.changes);
      onClose();
    } catch (e) {
      setError(why(e));
      setReview(false);
    } finally { setBusy(false); }
  };
  return (
    <Modal title={title} onClose={onClose} width="max-w-2xl">
      <FormFields fields={fields} values={values} onChange={(v) => { setValues(v); setReview(false); }} />
      <ErrorText text={error || errors[0] || ""} />
      {review && (
        <div className="mt-2 rounded border border-warn p-2">
          <b>Changes</b>
          <ul>{Object.entries(d.changes).map(([k, v]) => <li key={k}>{fields.find((f) => f.key === k)?.label}: {String(row[k] ?? "inherit")} → <b>{String(v ?? "inherit")}</b></li>)}</ul>
          <p className="text-warn">{warning}</p>
        </div>
      )}
      <div className="mt-3 flex justify-between gap-2">
        <span>{extra}</span>
        <span className="flex gap-2">
          <button className="btn" onClick={onClose}>Cancel</button>
          {review
            ? <button className="btn-primary" disabled={busy} onClick={save}>Confirm and save</button>
            : <button className="btn-primary" disabled={nothing || errors.length > 0} onClick={() => setReview(true)}>Review changes</button>}
        </span>
      </div>
    </Modal>
  );
}

const CATEGORIES: [string, string][] = [
  ["FOREX", "Forex"], ["METAL", "Metals"], ["INDEX", "Indices"], ["COMMODITY", "Commodities"], ["CRYPTO", "Crypto"], ["STOCK", "Stocks"], ["OPTION", "Options"],
];
const MODES = ["FULL", "CLOSE_ONLY", "DISABLED"] as const;
const MODE_HELP: Record<string, string> = {
  FULL: "clients can open and close trades",
  CLOSE_ONLY: "clients can only close existing trades",
  DISABLED: "clients cannot trade; prices are shown only",
};

export function Symbols({ writer }: { writer: boolean }) {
  const { data, error, reload } = useLoad<Row[]>("/api/v1/admin/instruments");
  const [edit, setEdit] = useState<Row | null>(null);
  const [bulk, setBulk] = useState<{ category: string; label: string; mode: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [bulkError, setBulkError] = useState("");
  const [open, setOpen] = useState<Record<string, boolean>>({});
  const accountGroups = useLoad<Row[]>("/api/v1/admin/groups");
  const [charges, setCharges] = useState<{ category: string; label: string } | null>(null);
  const [comm, setComm] = useState("");
  const [swapL, setSwapL] = useState("");
  const [swapS, setSwapS] = useState("");
  const [chargeError, setChargeError] = useState("");

  const groups = CATEGORIES.map(([key, label]) => ({ key, label, rows: (data ?? []).filter((i) => i.asset_class === key) }));
  const known = new Set(CATEGORIES.map(([k]) => k));
  const other = (data ?? []).filter((i) => !known.has(i.asset_class));
  if (other.length) groups.push({ key: "OTHER", label: "Other", rows: other });

  const modeSummary = (rows: Row[]) => {
    const n: Record<string, number> = {};
    for (const r of rows) n[r.trade_mode] = (n[r.trade_mode] ?? 0) + 1;
    return Object.entries(n).map(([m, c]) => `${c} ${m}`).join(" · ");
  };

  const applyBulk = async () => {
    if (!bulk) return;
    const rows = groups.find((g) => g.key === bulk.category)!.rows.filter((r) => r.trade_mode !== bulk.mode);
    setBusy(true);
    setBulkError("");
    const failed: string[] = [];
    for (const r of rows) {
      try { await api.patch(`/api/v1/admin/instruments/${r.id}`, { trade_mode: bulk.mode }); }
      catch (e) { failed.push(`${r.symbol} (${why(e)})`); }
    }
    setBusy(false);
    reload();
    if (failed.length) setBulkError(`Not changed: ${failed.join("; ")}`);
    setBulk(null);
  };

  const num = (v: string, allowNegative: boolean) => (allowNegative ? /^-?\d+(\.\d{1,2})?$/ : /^\d+(\.\d{1,2})?$/).test(v.trim());
  const openCharges = (category: string, label: string) => { setComm(""); setSwapL(""); setSwapS(""); setChargeError(""); setCharges({ category, label }); };
  const chargeProblem =
    (comm.trim() && !num(comm, false) ? "Commission must be a number of 0 or more, up to 2 decimals." : "") ||
    (swapL.trim() && !num(swapL, true) ? "Swap long must be a number, up to 2 decimals." : "") ||
    (swapS.trim() && !num(swapS, true) ? "Swap short must be a number, up to 2 decimals." : "") ||
    (!comm.trim() && !swapL.trim() && !swapS.trim() ? "Fill in at least one box." : "");

  const applyCharges = async () => {
    if (!charges) return;
    const rows = groups.find((g) => g.key === charges.category)!.rows;
    setBusy(true);
    setChargeError("");
    const failed: string[] = [];
    for (const r of rows) {
      if (swapL.trim() || swapS.trim()) {
        const body: Row = {};
        if (swapL.trim()) body.swap_long = swapL.trim();
        if (swapS.trim()) body.swap_short = swapS.trim();
        try { await api.patch(`/api/v1/admin/instruments/${r.id}`, body); } catch (e) { failed.push(`${r.symbol} swap (${why(e)})`); }
      }
      if (comm.trim()) {
        for (const g of accountGroups.data ?? []) {
          const old = (g.overrides as Row[]).find((o) => o.instrument_id === r.id);
          const body = { enabled: old?.enabled ?? true, spread_markup_points: old?.spread_markup_points ?? null,
            swap_long: old?.swap_long ?? null, swap_short: old?.swap_short ?? null, commission_per_lot: comm.trim() };
          try { await api.request("PUT", `/api/v1/admin/groups/${g.id}/symbols/${r.id}`, body); }
          catch (e) { failed.push(`${r.symbol} commission in ${g.name} (${why(e)})`); }
        }
      }
    }
    setBusy(false);
    reload();
    accountGroups.reload();
    if (failed.length) { setChargeError(`Not changed: ${failed.join("; ")}`); return; }
    setCharges(null);
  };

  return (
    <Card title="Symbols">
      <ErrorText text={error || bulkError} />
      {groups.filter((g) => g.rows.length > 0).map((g) => (
        <section key={g.key} aria-label={g.label} className="mb-2 rounded border border-line">
          <div className="flex flex-wrap items-center gap-2 bg-raised/60 px-3 py-2">
            <button className="font-semibold" aria-expanded={open[g.key] !== false} onClick={() => setOpen({ ...open, [g.key]: open[g.key] === false })}>
              {open[g.key] === false ? "▸" : "▾"} {g.label} ({g.rows.length})
            </button>
            <span className="text-muted">{modeSummary(g.rows)}</span>
            <span className="ml-auto flex items-center gap-2">
              <button className="btn py-1" disabled={!writer || !accountGroups.data} onClick={() => openCharges(g.key, g.label)}>Commission and swap…</button>
              <label className="text-muted" htmlFor={`mode-${g.key}`}>Mode for all {g.label.toLowerCase()}</label>
              <select id={`mode-${g.key}`} className="field w-auto py-1" disabled={!writer} value=""
                onChange={(e) => e.target.value && setBulk({ category: g.key, label: g.label, mode: e.target.value })}>
                <option value="">Set…</option>
                {MODES.map((m) => <option key={m} value={m}>{m}</option>)}
              </select>
            </span>
          </div>
          {open[g.key] !== false && (
            <Table label={`${g.label} symbols`} head={["Symbol", "Markup", "Min spread", "Mode", "Qty", "Swap L / S", "Stale ms", "Spike %", "Active", ""]}>
              {g.rows.map((i) => (
                <tr key={i.id} className="hover:bg-raised/60"><td className="td"><b>{i.symbol}</b></td><td className="td">{i.spread_markup_points}</td>
                  <td className="td">{i.min_spread_points}</td><td className="td">{i.trade_mode}</td><td className="td">{i.volume_min}–{i.volume_max}</td>
                  <td className="td">{i.swap_long} / {i.swap_short}</td><td className="td">{i.stale_after_ms}</td><td className="td">{i.max_tick_jump_pct}</td>
                  <td className="td">{i.is_active ? "yes" : "no"}</td>
                  <td className="td"><button className="btn py-0" disabled={!writer} aria-label={`Edit ${i.symbol}`} onClick={() => setEdit(i)}>Edit</button></td></tr>
              ))}
            </Table>
          )}
        </section>
      ))}
      {charges && (
        <Modal title={`Commission and swap for all ${charges.label.toLowerCase()}`} onClose={() => setCharges(null)}>
          <p className="mb-2 text-muted">Applies to all {groups.find((g) => g.key === charges.category)!.rows.length} symbols in {charges.label}. Leave a box empty to keep its current values.</p>
          <div className="grid grid-cols-2 gap-2">
            <label className="col-span-2">Commission per qty (when a trade opens, all account groups)
              <input className="field mt-1" inputMode="decimal" value={comm} placeholder="e.g. 0" onChange={(e) => setComm(e.target.value)} /></label>
            <label>Swap long (per night)
              <input className="field mt-1" inputMode="decimal" value={swapL} placeholder="e.g. 0" onChange={(e) => setSwapL(e.target.value)} /></label>
            <label>Swap short (per night)
              <input className="field mt-1" inputMode="decimal" value={swapS} placeholder="e.g. 0" onChange={(e) => setSwapS(e.target.value)} /></label>
          </div>
          <ErrorText text={chargeError || chargeProblem} />
          <p className="mt-2 text-warn">Applies to every client within seconds. Commission is set on each symbol for every account group, so it replaces any symbol commission already set.</p>
          <div className="mt-3 flex justify-end gap-2">
            <button className="btn" onClick={() => setCharges(null)}>Cancel</button>
            <button className="btn-primary" disabled={busy || chargeProblem !== ""} onClick={() => void applyCharges()}>{busy ? "Working…" : "Apply to all"}</button>
          </div>
        </Modal>
      )}
      {bulk && (
        <Confirm title={`Set ${bulk.label} to ${bulk.mode}`} busy={busy} onNo={() => setBulk(null)} onYes={() => void applyBulk()}
          lines={[
            `${groups.find((g) => g.key === bulk.category)!.rows.length} symbols in ${bulk.label} will be set to ${bulk.mode}: ${MODE_HELP[bulk.mode]}.`,
            `Now: ${modeSummary(groups.find((g) => g.key === bulk.category)!.rows)}`,
          ]}
          warning="Applies to every client within seconds. Open positions stay open. To wind a category down, use CLOSE_ONLY first." />
      )}
      {edit && <Editor title={`Symbol ${edit.symbol}`} fields={SYMBOL_FIELDS} row={edit} onClose={() => setEdit(null)}
        warning="Applies to every client within seconds (feed settings within 30 s). A wider spread can trigger stop-losses and stop-outs on open positions."
        onSave={async (body) => { await api.patch(`/api/v1/admin/instruments/${edit.id}`, body); reload(); }} />}
    </Card>
  );
}

export function Groups({ writer }: { writer: boolean }) {
  const groups = useLoad<Row[]>("/api/v1/admin/groups");
  const symbols = useLoad<Row[]>("/api/v1/admin/instruments");
  const limits = useLoad<Row[]>("/api/v1/admin/limits");
  const [edit, setEdit] = useState<Row | null>(null);
  const [override, setOverride] = useState<{ group: Row; instrument: Row; row: Row; exists: boolean } | null>(null);
  const [limit, setLimit] = useState<Row | null>(null);
  const [error, setError] = useState("");
  const [removing, setRemoving] = useState<Row | null>(null);
  const name = (list: Row[] | null, id: number | null, key: string) => (id === null ? "All" : (list?.find((x) => x.id === id)?.[key] ?? id));
  const limitFields: Field[] = [
    // empty = "All": a valid choice, sent as null
    { ...select("group", "Group", ["", ...(groups.data?.map((g) => g.name) ?? [])]), nullable: true },
    { ...select("symbol", "Symbol", ["", ...(symbols.data?.map((s) => s.symbol) ?? [])]), nullable: true },
    dec("max_position_lots", "Max qty per position", true), dec("max_account_gross_lots", "Max qty per account + symbol", true),
    { key: "max_open_positions", label: "Max open positions", type: "int", nullable: true }, dec("max_house_net_lots", "Max house net (qty)", true),
    bool("is_active", "Active"),
  ];
  const act = (p: Promise<unknown>, after: () => void) => p.then(() => { setError(""); after(); }).catch((e) => setError(why(e)));
  return (
    <div className="space-y-3">
      <ErrorText text={error || groups.error || limits.error || symbols.error} />
      {groups.data?.map((g) => (
        <Card key={g.id} title={`${g.name} (${g.currency})`} actions={
          <span className="flex gap-2">
            <select className="field w-auto" aria-label={`Add symbol override for ${g.name}`} value="" disabled={!writer}
              onChange={(e) => {
                const inst = symbols.data!.find((s) => String(s.id) === e.target.value)!;
                const row = g.overrides.find((o: Row) => o.instrument_id === inst.id);
                setOverride({ group: g, instrument: inst, row: row ?? { enabled: true }, exists: !!row });
              }}>
              <option value="">Symbol override…</option>
              {symbols.data?.map((s) => <option key={s.id} value={s.id}>{s.symbol}</option>)}
            </select>
            <button className="btn" disabled={!writer} aria-label={`Edit group ${g.name}`} onClick={() => setEdit(g)}>Edit conditions</button>
          </span>
        }>
          <p className="p-1 text-muted">Leverage 1:{g.default_leverage} (max 1:{g.max_leverage}) · margin call {g.margin_call_level}% · stop-out {g.stop_out_level}% · commission {g.commission_per_lot} · trades can be closed after {Math.round(g.min_close_seconds / 60 * 10) / 10} min</p>
          {g.overrides.length > 0 && (
            <Table label={`${g.name} overrides`} head={["Symbol", "Enabled", "Markup", "Commission", "Swap L / S"]}>
              {g.overrides.map((o: Row) => (
                <tr key={o.instrument_id}><td className="td">{o.symbol}</td><td className="td">{o.enabled ? "yes" : "no"}</td><td className="td">{o.spread_markup_points ?? "inherit"}</td>
                  <td className="td">{o.commission_per_lot ?? "inherit"}</td><td className="td">{o.swap_long ?? "inherit"} / {o.swap_short ?? "inherit"}</td></tr>
              ))}
            </Table>
          )}
        </Card>
      ))}
      <Card title="Exposure limits (the most specific row wins)" actions={
        <button className="btn" disabled={!writer || !groups.data || !symbols.data} onClick={() => setLimit({ group: null, symbol: null, is_active: true })}>New limit</button>
      }>
        <Table label="Exposure limits" head={["Group", "Symbol", "Position", "Account", "Positions", "House net", "Active", ""]} empty={limits.data?.length === 0}>
          {limits.data?.map((l) => (
            <tr key={l.id}><td className="td">{name(groups.data, l.group_id, "name")}</td><td className="td">{name(symbols.data, l.instrument_id, "symbol")}</td>
              <td className="td">{l.max_position_lots ?? "—"}</td><td className="td">{l.max_account_gross_lots ?? "—"}</td><td className="td">{l.max_open_positions ?? "—"}</td>
              <td className="td">{l.max_house_net_lots ?? "—"}</td><td className="td">{l.is_active ? "yes" : "no"}</td>
              <td className="td"><button className="btn py-0" disabled={!writer} aria-label={`Delete limit ${l.id}`} onClick={() => setRemoving(l)}>Delete</button></td></tr>
          ))}
        </Table>
      </Card>
      {removing && <Confirm title="Delete exposure limit" busy={false} onNo={() => setRemoving(null)}
        lines={[`Group: ${name(groups.data, removing.group_id, "name")} · Symbol: ${name(symbols.data, removing.instrument_id, "symbol")}`]}
        warning="New orders will no longer be checked against this limit."
        onYes={() => act(api.del(`/api/v1/admin/limits/${removing.id}`), limits.reload).finally(() => setRemoving(null))} />}
      {edit && <Editor title={`Group ${edit.name}`} fields={GROUP_FIELDS} row={edit} onClose={() => setEdit(null)}
        warning="Applies to every account in the group. Raising margin levels can immediately trigger margin calls and stop-outs."
        onSave={async (body) => { await api.patch(`/api/v1/admin/groups/${edit.id}`, body); groups.reload(); }} />}
      {override && <Editor whole title={`${override.group.name} · ${override.instrument.symbol}`} fields={OVERRIDE_FIELDS} row={override.row} onClose={() => setOverride(null)}
        warning="Empty fields inherit the symbol or group value. Disabling blocks new trades only; open positions stay closable."
        onSave={async (body) => { await api.request("PUT", `/api/v1/admin/groups/${override.group.id}/symbols/${override.instrument.id}`, body); groups.reload(); }}
        extra={override.exists && <button className="btn" onClick={() => act(api.del(`/api/v1/admin/groups/${override.group.id}/symbols/${override.instrument.id}`),
          () => { setOverride(null); groups.reload(); })}>Remove override</button>} />}
      {limit && <Editor whole title="Exposure limit" fields={limitFields} row={limit} onClose={() => setLimit(null)}
        warning="Saving replaces any existing limit for the same group and symbol."
        onSave={async ({ group, symbol, ...rest }) => {
          await api.request("PUT", "/api/v1/admin/limits", { ...rest,
            group_id: group ? groups.data!.find((g) => g.name === group)!.id : null,
            instrument_id: symbol ? symbols.data!.find((s) => s.symbol === symbol)!.id : null });
          limits.reload();
        }} />}
    </div>
  );
}
