/* USDT deposit helpers (display only: the server checks everything again). */
export type Network = "TRC20" | "BEP20";
export const NETWORKS: Record<Network, string> = { TRC20: "TRON (TRC20)", BEP20: "BNB Smart Chain (BEP20)" };

/** The public block explorer page of a transaction. `tx` is the normalised ID from the server. */
export function explorerUrl(network: Network, tx: string): string {
  const id = encodeURIComponent(tx);
  return network === "TRC20" ? `https://tronscan.org/#/transaction/${id}` : `https://bscscan.com/tx/${id}`;
}

/** Why a typed transaction ID can't be right, or "" when its shape is fine. */
export function txProblem(network: Network, tx: string): string {
  const t = tx.trim();
  if (!t) return "";
  const ok = network === "TRC20" ? /^[0-9a-fA-F]{64}$/.test(t) : /^(0x)?[0-9a-fA-F]{64}$/i.test(t);
  return ok ? "" : network === "TRC20" ? "A TRC20 transaction ID is 64 letters and numbers."
    : "A BEP20 transaction ID is 0x followed by 64 letters and numbers.";
}

export const validAmount = (v: string) => /^\d{1,9}(\.\d{1,2})?$/.test(v) && Number(v) > 0;
export const shortId = (tx: string) => (tx.length > 18 ? `${tx.slice(0, 10)}…${tx.slice(-6)}` : tx);
