import { qrMatrix } from "../lib/qrEncode";

/** A scannable QR code (dark squares on white, with the quiet border scanners need). */
export function QrCode({ text, size = 200 }: { text: string; size?: number }) {
  let rows: boolean[][];
  try {
    rows = qrMatrix(text);
  } catch {
    return null;
  }
  const n = rows.length;
  const squares = rows.flatMap((row, y) => row.map((dark, x) => (dark ? `M${x + 4} ${y + 4}h1v1h-1z` : ""))).join("");
  return (
    <svg width={size} height={size} viewBox={`0 0 ${n + 8} ${n + 8}`} role="img" aria-label="QR code to scan"
      shapeRendering="crispEdges" className="mx-auto rounded bg-white">
      <rect width={n + 8} height={n + 8} fill="#fff" />
      <path d={squares} fill="#000" />
    </svg>
  );
}
