/* Forex or Indian Market: two separate lists of symbols, one chosen at a time. */
import { SEGMENTS, useMarket } from "../store/market";

export default function MarketSwitch({ className = "", compact = false }: { className?: string; compact?: boolean }) {
  const segment = useMarket((s) => s.segment);
  const setSegment = useMarket((s) => s.setSegment);
  return (
    <div role="group" aria-label="Market" className={`flex rounded-lg bg-white/10 p-0.5 ${className}`}>
      {SEGMENTS.map(([id, label]) => (
        <button key={id} aria-pressed={segment === id} onClick={() => setSegment(id)}
          className={`flex-1 whitespace-nowrap rounded-md px-3 ${compact ? "py-1 text-[11px]" : "py-1.5 text-[12px]"} font-bold ${segment === id ? "bg-accent text-white" : "text-muted hover:text-ink"}`}>
          {label}
        </button>
      ))}
    </div>
  );
}
