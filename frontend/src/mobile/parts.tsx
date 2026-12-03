/* Small pieces shared by the phone screens. */
import { useEffect, useRef, useState, type ReactNode } from "react";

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

/** Swipe a card to the left to run its action (the red bar underneath shows what it does). */
export function SwipeAction({ label, onSwipe, disabled, children }: {
  label: string; onSwipe(): void; disabled?: boolean; children: ReactNode;
}) {
  const [dx, setDx] = useState(0);
  const start = useRef<{ x: number; y: number } | null>(null);
  const horizontal = useRef(false);
  const LIMIT = 110;
  return (
    <div className="relative overflow-hidden rounded-lg bg-sell">
      <span aria-hidden className="absolute inset-y-0 right-0 flex items-center pr-5 text-[14px] font-bold text-white">{label}</span>
      <div style={{ transform: `translateX(${dx}px)`, transition: start.current ? "none" : "transform 0.18s", touchAction: "pan-y" }}
        onTouchStart={(e) => { if (disabled) return; start.current = { x: e.touches[0].clientX, y: e.touches[0].clientY }; horizontal.current = false; }}
        onTouchMove={(e) => {
          if (!start.current) return;
          const mx = e.touches[0].clientX - start.current.x, my = e.touches[0].clientY - start.current.y;
          if (!horizontal.current && Math.abs(mx) > 12 && Math.abs(mx) > Math.abs(my)) horizontal.current = true;
          if (horizontal.current) setDx(Math.max(-160, Math.min(0, mx)));
        }}
        onTouchEnd={() => {
          const done = horizontal.current && dx <= -LIMIT;
          start.current = null; horizontal.current = false; setDx(0);
          if (done) onSwipe();
        }}>
        {children}
      </div>
    </div>
  );
}
