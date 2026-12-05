/* Back office: pay or reject USDT withdrawal requests. Pred X sends nothing: staff pay from the
 * company's own wallet, then record the transaction here. */
import { useState } from "react";
import { api, ApiError } from "../api/client";
import type { AdminWithdrawal } from "../api/types";
import { Modal } from "../components/ui";
import { money } from "../lib/num";
import { explorerUrl, NETWORKS, shortId, txProblem } from "../lib/usdt";
import { Card, ErrorText, Table, when, why, useLoad } from "./common";
import { MONEY_UNKNOWN, outcomeUnknown } from "./forms";

type State = "PENDING" | "PAID" | "REJECTED";

export default function Withdrawals({ writer }: { writer: boolean }) {
  const [state, setState] = useState<State>("PENDING");
  const list = useLoad<AdminWithdrawal[]>(`/api/v1/admin/withdrawals?state=${state}`, 10_000);
  const [review, setReview] = useState<{ w: AdminWithdrawal; pay: boolean } | null>(null);
  const [result, setResult] = useState("");
  const waiting = state === "PENDING";

  return (
    <Card title="USDT withdrawals" actions={
      <span className="flex gap-2">
        {(["PENDING", "PAID", "REJECTED"] as const).map((s) => (
          <button key={s} className={`btn capitalize ${state === s ? "border-accent" : ""}`} aria-pressed={state === s} onClick={() => setState(s)}>
            {s === "PENDING" ? "Waiting" : s.toLowerCase()}
          </button>
        ))}
      </span>
    }>
      <ErrorText text={list.error} />
      {result && <p role="status" className="p-1 text-up">{result}</p>}
      <Table label="Withdrawals" empty={list.data?.length === 0}
        head={["#", "Asked (UTC)", "Client", "Wallet ID", "Network", "Pay", "To address", waiting ? "" : state === "PAID" ? "Payment" : "Reason"]}>
        {list.data?.map((w) => (
          <tr key={w.id}>
            <td className="td">{w.id}</td><td className="td">{when(w.created_at)}</td>
            <td className="td">{w.email}</td><td className="td">{w.wallet ?? "—"}{w.login !== null && <span className="text-muted"> (from account {w.login})</span>}</td>
            <td className="td">{w.network}</td><td className="td font-semibold">{money(w.amount)} USDT</td>
            <td className="td select-all font-mono">{w.address}</td>
            <td className="td">
              {state === "PAID" && w.tx_hash ? <a className="text-accent underline" href={explorerUrl(w.network, w.tx_hash)} target="_blank" rel="noreferrer">{shortId(w.tx_hash)}</a>
                : state === "REJECTED" ? w.comment : (
                  <span className="flex justify-end gap-1">
                    <button className="btn-primary py-0" disabled={!writer || w.own} title={w.own ? "Another administrator has to handle your own withdrawal" : ""}
                      aria-label={`Pay withdrawal ${w.id}`} onClick={() => setReview({ w, pay: true })}>Mark paid</button>
                    <button className="btn py-0" disabled={!writer || w.own} aria-label={`Reject withdrawal ${w.id}`} onClick={() => setReview({ w, pay: false })}>Reject</button>
                  </span>
                )}
            </td>
          </tr>
        ))}
      </Table>
      {review && (
        <Review key={`${review.w.id}-${review.pay}`} w={review.w} pay={review.pay}
          onClose={() => { setReview(null); list.reload(); }} onDone={(text) => { setResult(text); setReview(null); list.reload(); }} />
      )}
    </Card>
  );
}

function Review({ w, pay, onClose, onDone }: { w: AdminWithdrawal; pay: boolean; onClose(): void; onDone(text: string): void }) {
  const [tx, setTx] = useState("");
  const [comment, setComment] = useState("");
  const [checked, setChecked] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const problem = pay ? txProblem(w.network, tx) : "";
  const valid = comment.trim().length >= 3 && checked && (!pay || (!!tx.trim() && !problem));

  const run = async () => {
    setBusy(true);
    setError("");
    try {
      await api.post(`/api/v1/admin/withdrawals/${w.id}/${pay ? "paid" : "reject"}`,
        pay ? { tx_hash: tx.trim(), comment: comment.trim() } : { comment: comment.trim() });
      onDone(pay ? `Withdrawal ${w.id} recorded as paid` : `Withdrawal ${w.id} rejected; the money is back in ${w.login === null ? "the main wallet" : `account ${w.login}`}`);
    } catch (e) {
      setError(e instanceof ApiError && outcomeUnknown(e.status) ? MONEY_UNKNOWN : why(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal title={`${pay ? "Pay" : "Reject"} withdrawal ${w.id}`} onClose={onClose} width="max-w-lg">
      <div className="space-y-3">
        <ul className="space-y-1">
          <li>Client {w.email}, {w.login === null ? `main wallet ${w.wallet}` : `account ${w.login}`}</li>
          <li>Amount: <b>{money(w.amount)} USDT</b> on {NETWORKS[w.network]}</li>
          <li className="break-all">To: <code className="select-all">{w.address}</code></li>
        </ul>
        {pay ? (
          <>
            <p className="rounded border border-warn bg-warn/10 p-2">Send the USDT from your company wallet <b>first</b>, then paste its transaction ID. Check that nobody else has already paid this request.</p>
            <label className="block"><span className="mb-1 block text-muted">Transaction ID of your payment</span>
              <input className="field font-mono" value={tx} maxLength={70} spellCheck={false} autoComplete="off" onChange={(e) => setTx(e.target.value.trim())} />
            </label>
            {problem && <p className="text-down">{problem}</p>}
          </>
        ) : (
          <p>The amount goes back where it was taken from. Reject only if you have <b>not</b> sent the money.</p>
        )}
        <label className="block"><span className="mb-1 block text-muted">{pay ? "Comment (audit log)" : "Reason (the client sees it)"}</span>
          <input className="field" maxLength={180} value={comment} onChange={(e) => setComment(e.target.value)} />
        </label>
        <label className="flex gap-2"><input type="checkbox" checked={checked} onChange={(e) => setChecked(e.target.checked)} />
          <span>{pay ? "I sent exactly this amount to this address, and the explorer shows it as successful." : "No payment has been sent for this request."}</span>
        </label>
        <ErrorText text={error} />
        <div className="flex justify-end gap-2">
          <button className="btn" onClick={onClose}>Cancel</button>
          <button className="btn-primary" disabled={!valid || busy} onClick={() => void run()}>
            {busy ? "Working…" : pay ? "Record as paid" : "Reject and refund"}
          </button>
        </div>
      </div>
    </Modal>
  );
}
