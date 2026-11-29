import { useCallback, useEffect, useState, type ReactNode } from "react";
import { api, ApiError } from "../api/client";
import { Modal } from "../components/ui";
import type { Field, Values } from "./forms";

export const why = (e: unknown) => (e instanceof ApiError ? `${e.code}: ${e.message}` : String(e));
export const when = (iso: string) => iso.slice(0, 19).replace("T", " ");

/** GET with reload and optional auto-refresh; a late answer for an old path is ignored. */
export function useLoad<T>(path: string | null, everyMs?: number) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState("");
  const [n, setN] = useState(0);
  useEffect(() => setData(null), [path]);
  useEffect(() => {
    if (path === null) return;
    let alive = true;
    let timer: ReturnType<typeof setTimeout>;
    const run = () =>
      api.get<T>(path)
        .then((d) => alive && (setData(d), setError("")))
        .catch((e) => alive && setError(why(e)))
        .finally(() => { if (alive && everyMs) timer = setTimeout(run, everyMs); });
    void run();
    return () => { alive = false; clearTimeout(timer); };
  }, [path, n, everyMs]);
  return { data, error, reload: useCallback(() => setN((x) => x + 1), []) };
}

export function Table({ label, head, children, empty }: { label: string; head: string[]; children: ReactNode; empty?: boolean }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full border-collapse" aria-label={label}>
        <thead><tr>{head.map((h, i) => <th key={i} className="th">{h}</th>)}</tr></thead>
        <tbody>
          {children}
          {empty && <tr><td colSpan={head.length} className="p-3 text-center text-muted">Nothing to show</td></tr>}
        </tbody>
      </table>
    </div>
  );
}

export const Card = ({ title, children, actions }: { title: string; children: ReactNode; actions?: ReactNode }) => (
  <section className="rounded border border-line bg-panel">
    <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-3 py-2">
      <h2 className="font-semibold">{title}</h2>
      {actions}
    </div>
    <div className="p-2">{children}</div>
  </section>
);

export const ErrorText = ({ text }: { text: string }) => (text ? <p role="alert" className="p-1 text-down">{text}</p> : null);

export function FormFields({ fields, values, onChange, disabled }: {
  fields: Field[]; values: Values; onChange(v: Values): void; disabled?: boolean;
}) {
  return (
    <div className="grid grid-cols-2 gap-2">
      {fields.map((f) => (
        <label key={f.key} className={f.type === "bool" ? "flex items-center gap-2" : "block"}>
          {f.type === "bool" ? (
            <>
              <input type="checkbox" disabled={disabled} checked={Boolean(values[f.key])}
                onChange={(e) => onChange({ ...values, [f.key]: e.target.checked })} />
              <span>{f.label}</span>
            </>
          ) : (
            <>
              <span className="mb-1 block text-muted">{f.label}</span>
              {f.type === "select" ? (
                <select className="field" disabled={disabled} value={String(values[f.key])}
                  onChange={(e) => onChange({ ...values, [f.key]: e.target.value })}>
                  {f.options!.map((o) => <option key={o} value={o}>{o === "" ? "All" : o}</option>)}
                </select>
              ) : (
                <input className="field" disabled={disabled} value={String(values[f.key])}
                  placeholder={f.nullable ? "inherit / none" : ""} inputMode={f.type === "text" ? "text" : "decimal"}
                  onChange={(e) => onChange({ ...values, [f.key]: e.target.value })} />
              )}
              {f.hint && <span className="text-[11px] text-muted">{f.hint}</span>}
            </>
          )}
        </label>
      ))}
    </div>
  );
}

/** A second step before anything that moves money or changes trading conditions. */
export function Confirm({ title, lines, warning, busy, onYes, onNo }: {
  title: string; lines: string[]; warning?: string; busy: boolean; onYes(): void; onNo(): void;
}) {
  return (
    <Modal title={title} onClose={onNo}>
      <ul className="mb-3 space-y-1">{lines.map((l, i) => <li key={i}>{l}</li>)}</ul>
      {warning && <p className="mb-3 text-warn">{warning}</p>}
      <div className="flex justify-end gap-2">
        <button className="btn" onClick={onNo}>Cancel</button>
        <button className="btn-primary" disabled={busy} onClick={onYes}>{busy ? "Working…" : "Confirm"}</button>
      </div>
    </Modal>
  );
}
