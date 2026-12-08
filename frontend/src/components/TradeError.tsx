import { useEffect } from "react";
import { useTradeError } from "../store/tradeError";

/** Pop-up shown at the top of the screen when the server refuses a trade action. */
export function TradeError() {
  const { title, text, clear } = useTradeError();
  useEffect(() => {
    if (!text) return;
    const t = setTimeout(clear, 8000);
    return () => clearTimeout(t);
  }, [text, clear]);
  if (!text) return null;
  return (
    <div className="pointer-events-none fixed inset-x-0 top-3 z-[100] flex justify-center px-3" aria-live="assertive">
      <div role="alert" className="pointer-events-auto flex w-full max-w-md gap-3 rounded-lg border border-red-500 bg-panel p-3 shadow-2xl">
        <div className="flex-1">
          <b className="block text-red-500">{title}</b>
          <span className="text-ink">{text}</span>
        </div>
        <button className="self-start px-1 text-muted hover:text-ink" aria-label="Dismiss" onClick={clear}>✕</button>
      </div>
    </div>
  );
}
