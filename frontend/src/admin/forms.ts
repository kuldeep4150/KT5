/* Settings-form logic: turn edited text back into the API's types and send only real changes. */
export type FieldType = "text" | "int" | "dec" | "bool" | "select";
export interface Field { key: string; label: string; type: FieldType; options?: string[]; nullable?: boolean; hint?: string }
export type Values = Record<string, string | boolean>;
type Raw = Record<string, unknown>;

export function toValues(fields: Field[], row: Raw): Values {
  return Object.fromEntries(
    fields.map((f) => [f.key, f.type === "bool" ? Boolean(row[f.key]) : row[f.key] == null ? "" : String(row[f.key])]),
  );
}

/** One field's API value, or an error message. Decimals stay strings (never floats). */
export function parseField(f: Field, v: string | boolean): { value: unknown } | { error: string } {
  if (f.type === "bool") return { value: Boolean(v) };
  const s = String(v).trim();
  if (s === "") return f.nullable ? { value: null } : { error: `${f.label} is required` };
  if (f.type === "int") return /^-?\d+$/.test(s) ? { value: Number(s) } : { error: `${f.label} must be a whole number` };
  if (f.type === "dec") return /^-?\d+(\.\d+)?$/.test(s) ? { value: s } : { error: `${f.label} must be a number` };
  return { value: s };
}

const same = (a: unknown, b: unknown) =>
  typeof a === "string" && typeof b === "string" && /^-?\d+(\.\d+)?$/.test(a) && /^-?\d+(\.\d+)?$/.test(b)
    ? normal(a) === normal(b)
    : a === b;
const normal = (s: string) => (s.includes(".") ? s.replace(/0+$/, "").replace(/\.$/, "") : s);

export function diff(fields: Field[], original: Raw, edited: Values): { changes: Raw; errors: string[] } {
  const changes: Raw = {};
  const errors: string[] = [];
  for (const f of fields) {
    const parsed = parseField(f, edited[f.key]);
    if ("error" in parsed) {
      errors.push(parsed.error);
      continue;
    }
    const before = f.type === "bool" ? Boolean(original[f.key]) : (original[f.key] ?? null);
    if (!same(parsed.value, before)) changes[f.key] = parsed.value;
  }
  return { changes, errors };
}

/** Every field, for endpoints that replace a whole row (overrides, limits). */
export function all(fields: Field[], edited: Values): { body: Raw; errors: string[] } {
  const body: Raw = {};
  const errors: string[] = [];
  for (const f of fields) {
    const parsed = parseField(f, edited[f.key]);
    if ("error" in parsed) errors.push(parsed.error);
    else body[f.key] = parsed.value;
  }
  return { body, errors };
}

export const STAFF = ["DEALER", "RISK_MANAGER", "ADMIN", "SUPERADMIN"];
export const isStaff = (role?: string) => !!role && STAFF.includes(role);
export const canWrite = (role?: string) => role === "ADMIN" || role === "SUPERADMIN";

/** No answer, or a server/gateway failure: the server may or may not have done the work. */
export const outcomeUnknown = (status: number) => status === 0 || status >= 500;
export const MONEY_UNKNOWN =
  "No confirmation from the server: this may or may not have been posted. Check the ledger below first. " +
  "Pressing Review again without changing anything or leaving this account cannot post it twice.";
