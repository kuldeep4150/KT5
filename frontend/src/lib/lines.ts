/* The horizontal lines a chart shows for one symbol, and what dragging one means. */
import type { Order, Position } from "../api/types";

export type LineKind = "entry" | "sl" | "tp" | "pending" | "psl" | "ptp";
export interface ChartLine { id: string; kind: LineKind; ticket: number; price: string; title: string }

export function buildLines(symbol: string, positions: Position[], orders: Order[]): ChartLine[] {
  const out: ChartLine[] = [];
  const add = (kind: LineKind, ticket: number, price: string | null, title: string) => {
    if (price !== null) out.push({ id: `${kind}:${ticket}`, kind, ticket, price, title });
  };
  for (const p of positions.filter((p) => p.symbol === symbol)) {
    add("entry", p.ticket, p.price_open, `#${p.ticket} ${p.side} ${p.volume}`);
    add("sl", p.ticket, p.sl, `SL #${p.ticket}`);
    add("tp", p.ticket, p.tp, `TP #${p.ticket}`);
  }
  for (const o of orders.filter((o) => o.symbol === symbol)) {
    add("pending", o.ticket, o.price_trigger, `#${o.ticket} ${o.type.replace("_", " ")} ${o.volume_initial}`);
    add("psl", o.ticket, o.sl, `SL #${o.ticket}`);
    add("ptp", o.ticket, o.tp, `TP #${o.ticket}`);
  }
  return out;
}

export type DragResult =
  | { type: "position"; ticket: number; sl: string | null; tp: string | null; label: "SL" | "TP" }
  | { type: "order"; ticket: number; price: string; sl: string | null; tp: string | null };

/** Dragging a position's ENTRY line creates its TP or SL, depending on which side it's dropped:
 *  profit side = take-profit, loss side = stop-loss (MT5 behaviour). The entry itself never moves. */
export function dragResult(line: ChartLine, newPrice: string, positions: Position[], orders: Order[]): DragResult | null {
  if (line.kind === "entry" || line.kind === "sl" || line.kind === "tp") {
    const p = positions.find((x) => x.ticket === line.ticket);
    if (!p) return null;
    let kind: "sl" | "tp" = line.kind === "sl" ? "sl" : "tp";
    if (line.kind === "entry") {
      const above = Number(newPrice) > Number(p.price_open);
      kind = above === (p.side === "BUY") ? "tp" : "sl";
    }
    return { type: "position", ticket: p.ticket, sl: kind === "sl" ? newPrice : p.sl, tp: kind === "tp" ? newPrice : p.tp, label: kind === "sl" ? "SL" : "TP" };
  }
  const o = orders.find((x) => x.ticket === line.ticket);
  if (!o || o.price_trigger === null) return null;
  return {
    type: "order", ticket: o.ticket,
    price: line.kind === "pending" ? newPrice : o.price_trigger,
    sl: line.kind === "psl" ? newPrice : o.sl,
    tp: line.kind === "ptp" ? newPrice : o.tp,
  };
}
