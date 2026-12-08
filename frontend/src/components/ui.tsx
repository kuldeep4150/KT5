import { useRef, useState, type ReactNode } from "react";
import { D, isNum } from "../lib/num";

/** A window over the page. Drag it by its title bar to move it out of the way (it never leaves the screen). */
export function Modal({ title, onClose, children, width = "max-w-md" }: {
  title: string; onClose(): void; children: ReactNode; width?: string;
}) {
  const [pos, setPos] = useState({ x: 0, y: 0 });
  const grab = useRef<{ px: number; py: number; x: number; y: number } | null>(null);
  const limit = (v: number, span: number) => Math.max(-span, Math.min(span, v));
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-3" onMouseDown={onClose}>
      <div role="dialog" aria-modal="true" aria-label={title} onMouseDown={(e) => e.stopPropagation()}
        style={{ transform: `translate(${pos.x}px, ${pos.y}px)` }}
        className={`max-h-full w-full ${width} overflow-auto rounded border border-line bg-panel shadow-2xl`}>
        <div className="flex cursor-move touch-none select-none items-center justify-between border-b border-line px-3 py-2"
          title="Drag to move this window"
          onPointerDown={(e) => {
            if ((e.target as HTMLElement).closest("button")) return;
            e.currentTarget.setPointerCapture(e.pointerId);
            grab.current = { px: e.clientX, py: e.clientY, x: pos.x, y: pos.y };
          }}
          onPointerMove={(e) => {
            const g = grab.current;
            if (!g) return;
            setPos({ x: limit(g.x + e.clientX - g.px, window.innerWidth), y: limit(g.y + e.clientY - g.py, window.innerHeight) });
          }}
          onPointerUp={() => { grab.current = null; }}
          onPointerCancel={() => { grab.current = null; }}>
          <h2 className="text-sm font-semibold">{title}</h2>
          <button className="px-2 text-muted hover:text-ink" aria-label="Close dialog" onClick={onClose}>✕</button>
        </div>
        <div className="p-3">{children}</div>
      </div>
    </div>
  );
}

/** A row of small figure cards: [label, value, extra class]. */
export function Stats({ label, items }: { label: string; items: [string, string, string?][] }) {
  return (
    <dl className="grid shrink-0 grid-cols-[repeat(auto-fit,minmax(9rem,1fr))] gap-2 bg-bg p-3 max-md:grid-cols-3 max-md:gap-1 max-md:p-1.5" aria-label={label}>
      {items.map(([k, v, cls]) => (
        <div key={k} className="min-w-0 rounded-lg border border-line bg-panel px-3 py-2 max-md:px-2 max-md:py-1">
          <dt className="truncate text-muted max-md:text-[10px] max-md:leading-tight">{k}</dt>
          <dd className={`truncate text-base font-semibold max-md:text-[13px] ${cls ?? ""}`}>{v}</dd>
        </div>
      ))}
    </dl>
  );
}

/** A decimal input with -/+ buttons. `onStep` decides the new value. */
export function Stepper({ label, value, onChange, onStep, placeholder }: {
  label: string; value: string; onChange(v: string): void; onStep(dir: 1 | -1): void; placeholder?: string;
}) {
  const bad = value !== "" && (!isNum(value) || D(value).lte(0));
  return (
    // not a <label>: a click on a label presses its first button, which would change the value
    <div className="block">
      <span className="mb-1 block text-muted">{label}</span>
      <span className="flex">
        <button type="button" className="btn rounded-r-none" aria-label={`Decrease ${label}`} onClick={() => onStep(-1)}>−</button>
        <input className={`field rounded-none text-center ${bad ? "border-down" : ""}`} inputMode="decimal"
          aria-label={label} placeholder={placeholder} value={value}
          onChange={(e) => onChange(e.target.value.replace(",", "."))} />
        <button type="button" className="btn rounded-l-none" aria-label={`Increase ${label}`} onClick={() => onStep(1)}>+</button>
      </span>
    </div>
  );
}

/** Step a price by one pip; an empty field starts from `seed`. */
export function stepPrice(value: string, dir: 1 | -1, seed: string, digits: number): string {
  if (!isNum(value)) return D(seed).toFixed(digits);
  const pip = D(10).pow(-digits).times(digits === 3 || digits === 5 ? 10 : 1);
  return D(value).plus(pip.times(dir)).toFixed(digits);
}
