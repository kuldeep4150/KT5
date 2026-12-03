/* Small pieces shared by the phone screens. */
import { useEffect, useState } from "react";

/** A button that needs a second tap: the first tap arms it, and it disarms itself after three seconds. */
export function ConfirmButton({ label, armed: armedLabel, onConfirm, disabled, tone = "btn" }: {
  label: string; armed: string; onConfirm(): void; disabled?: boolean; tone?: string;
}) {
  const [armed, setArmed] = useState(false);
  useEffect(() => {
    if (!armed) return;
    const t = setTimeout(() => setArmed(false), 3000);
    return () => clearTimeout(t);
  }, [armed]);
  return (
    <button className={`${armed ? "rounded border border-sell bg-sell font-semibold text-white" : tone} flex-1 py-2.5 text-[13px] disabled:opacity-40`}
      disabled={disabled} onClick={() => { if (armed) { setArmed(false); onConfirm(); } else setArmed(true); }}>
      {armed ? armedLabel : label}
    </button>
  );
}

/** One label and value per line, as the MetaTrader phone app lists account figures. */
export function Rows({ label, items }: { label: string; items: [string, string, string?][] }) {
  return (
    <dl className="divide-y divide-line/40 rounded-lg border border-line bg-panel px-2.5" aria-label={label}>
      {items.map(([k, v, cls]) => (
        <div key={k} className="flex items-baseline justify-between gap-3 py-1">
          <dt className="text-[13px]">{k}</dt>
          <dd className={`text-[13px] font-semibold ${cls ?? ""}`}>{v}</dd>
        </div>
      ))}
    </dl>
  );
}

export const utc = (iso: string) => new Date(iso).toISOString().slice(0, 16).replace("T", " ");

/** "2026.11.30 06:09:06" in UTC, the way MetaTrader lists times. */
export const stamp = (iso: string) => new Date(iso).toISOString().slice(0, 19).replace("T", " ").replace(/-/g, ".");
