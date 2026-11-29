/** An authenticator setup key in groups of four, easier to type on a phone. */
export function groupKey(secret: string): string {
  return (secret.match(/.{1,4}/g) ?? []).join(" ");
}
