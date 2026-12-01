/** Up to two initials for the round profile button: first and last word of the name. */
export function initials(name: string | null | undefined): string {
  const words = (name ?? "").trim().split(/\s+/).filter(Boolean);
  if (!words.length) return "?";
  const first = [...words[0]][0];
  const last = words.length > 1 ? [...words[words.length - 1]][0] : "";
  return (first + last).toUpperCase();
}

/** The two symbols pinned in Market Watch:the chosen ones while tradable, else sensible ones. */
export function featuredSymbols(chosen: string[], tradable: string[]): string[] {
  const picked: string[] = [];
  for (const s of [...chosen, "XAUUSD", "BTCUST", ...tradable]) {
    if (picked.length < 2 && tradable.includes(s) && !picked.includes(s)) picked.push(s);
  }
  return picked;
}
