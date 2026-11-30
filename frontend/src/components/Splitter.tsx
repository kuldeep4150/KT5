/* The bar between two panels: drag it (or use the arrow keys) to resize; double-click restores. */
import { useRef } from "react";
import { SIZES, useLayout, type Panel } from "../store/layout";

const STEP = 16;

export default function Splitter({ panel, label }: { panel: Panel; label: string }) {
  const size = useLayout((s) => s[panel]);
  const resize = useLayout((s) => s.resize);
  const start = useRef<{ at: number; size: number } | null>(null);
  const side = panel === "watch"; // a vertical bar: the list grows to the right, the trade panel grows upwards
  const keys: Record<string, number> = side ? { ArrowLeft: -STEP, ArrowRight: STEP } : { ArrowDown: -STEP, ArrowUp: STEP };

  /** What is on screen can be smaller than what was chosen, on a small window: drag from what is seen. */
  const shown = (bar: HTMLElement) => {
    const el = (side ? bar.previousElementSibling : bar.nextElementSibling) as HTMLElement | null;
    return (side ? el?.offsetWidth : el?.offsetHeight) || size;
  };

  return (
    <div role="separator" tabIndex={0} aria-label={label} aria-orientation={side ? "vertical" : "horizontal"}
      aria-valuenow={size} aria-valuemin={SIZES[panel].min} aria-valuemax={SIZES[panel].max}
      title={`${label}: drag, or double-click for the standard size`}
      className={`group relative z-20 hidden shrink-0 touch-none select-none items-center justify-center bg-line outline-none hover:bg-accent focus-visible:bg-accent md:flex ${side ? "w-1.5 cursor-col-resize" : "h-1.5 cursor-row-resize"}`}
      onPointerDown={(e) => {
        if (e.button !== 0) return;
        e.preventDefault();
        e.currentTarget.setPointerCapture(e.pointerId);
        start.current = { at: side ? e.clientX : e.clientY, size: shown(e.currentTarget) };
      }}
      onPointerMove={(e) => {
        if (!start.current) return;
        const moved = (side ? e.clientX : e.clientY) - start.current.at;
        resize(panel, start.current.size + (side ? moved : -moved));
      }}
      onPointerUp={() => { start.current = null; }}
      onPointerCancel={() => { start.current = null; }}
      onDoubleClick={() => resize(panel, SIZES[panel].initial)}
      onKeyDown={(e) => {
        const by = keys[e.key];
        if (by === undefined) return;
        e.preventDefault();
        resize(panel, shown(e.currentTarget) + by);
      }}>
      <span aria-hidden="true"
        className={`pointer-events-none absolute flex items-center justify-center rounded-full border border-line bg-panel text-[11px] leading-none text-muted shadow group-hover:border-accent group-hover:text-accent ${side ? "h-10 w-4" : "left-24 h-4 w-10"}`}>
        {side ? "↔" : "↕"}
      </span>
    </div>
  );
}
