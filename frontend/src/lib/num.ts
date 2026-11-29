/* Decimal-safe helpers. Trading values are strings; never do money math in floats. */
import Decimal from "decimal.js";

export const D = (v: string | number) => new Decimal(v);

export function isNum(v: string): boolean {
  return /^-?\d+(\.\d+)?$/.test(v.trim());
}

/** "1234567.5" -> "1 234 567.50" (MT5-style grouping). */
export function money(v: string | null | undefined): string {
  if (v === null || v === undefined) return "—";
  const fixed = D(v).toFixed(2);
  const sign = fixed.startsWith("-") ? "-" : "";
  const [int, frac] = fixed.replace("-", "").split(".");
  return `${sign}${int.replace(/\B(?=(\d{3})+(?!\d))/g, " ")}.${frac}`;
}

export const signClass = (v: string | null | undefined) =>
  v === null || v === undefined || D(v).isZero() ? "text-ink" : D(v).isNegative() ? "text-down" : "text-up";

/** A pip is 10 points on 3/5-digit quotes, otherwise 1 point. */
export const pipSize = (digits: number) => D(10).pow(-digits).times(digits === 3 || digits === 5 ? 10 : 1);

/** Signed distance in pips from `from` to `to`. */
export function pips(from: string, to: string, digits: number): string {
  return D(to).minus(from).dividedBy(pipSize(digits)).toDecimalPlaces(1).toString();
}

interface VolumeRules { volume_min: string; volume_max: string; volume_step: string }

/** Step a lot size by the instrument's volume step, clamped to [min, max] and kept on the step grid. */
export function stepVolume(v: string, dir: 1 | -1 | 0, spec: VolumeRules): string {
  const min = D(spec.volume_min), max = D(spec.volume_max), step = D(spec.volume_step);
  const start = isNum(v) ? D(v) : min;
  let x = start.minus(min).dividedBy(step).toDecimalPlaces(0, Decimal.ROUND_HALF_UP).plus(dir).times(step).plus(min);
  if (x.lt(min)) x = min;
  if (x.gt(max)) x = max;
  return x.toFixed(Math.max(2, step.decimalPlaces()));
}

/** The volume exactly as typed (2+ dp), or null if it isn't valid. Used where an order is sent
 *  without a confirmation step: a typo must never be "corrected" into a different position size. */
export function exactVolume(v: string, spec: VolumeRules): string | null {
  if (!isNum(v)) return null;
  const snapped = stepVolume(v, 0, spec);
  return D(snapped).eq(v) ? snapped : null;
}

export const roundPrice = (v: number | string, digits: number) => D(v).toFixed(digits);

/** Split a price for display: [leading, big pip digits, fractional pip]. */
export function splitPrice(p: string, digits: number): [string, string, string] {
  const fracLen = digits === 3 || digits === 5 ? 1 : 0;
  const frac = fracLen ? p.slice(-fracLen) : "";
  const core = fracLen ? p.slice(0, -fracLen) : p;
  return [core.slice(0, -2), core.slice(-2), frac];
}

export const newRequestId = () =>
  globalThis.crypto?.randomUUID?.() ?? `${Date.now()}-${Math.random().toString(36).slice(2)}`;
