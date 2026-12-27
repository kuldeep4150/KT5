/* The Referral and Support screens of the profile menu. The Referral screen shows the client's own code and the people who registered with it; no reward is paid. */
import { useEffect, useState } from "react";
import { api } from "../api/client";
import { useSession } from "../store/me";
import { useTrading } from "../store/trading";
import { useSupport } from "../store/support";
import { useUi } from "../store/ui";

function Screen({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="h-full overflow-auto bg-bg p-3" aria-label={title}>
      <div className="max-w-2xl space-y-3">
        <h1 className="text-base font-semibold">{title}</h1>
        {children}
      </div>
    </section>
  );
}

const Card = ({ children }: { children: React.ReactNode }) => <div className="rounded-lg border border-line bg-panel p-4">{children}</div>;

function CopyButton({ text, label }: { text: string; label: string }) {
  const [done, setDone] = useState(false);
  return (
    <button className="btn-primary" onClick={() => {
      navigator.clipboard.writeText(text).then(() => setDone(true)).catch(() => setDone(false));
    }}>{done ? "Copied" : label}</button>
  );
}

interface MyReferrals { code: string; count: number; items: { name: string; joined_at: string }[] }

export function ReferralPage() {
  const [data, setData] = useState<MyReferrals | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => { api.get<MyReferrals>("/api/v1/auth/me/referrals").then(setData).catch(() => setFailed(true)); }, []);
  const code = data?.code ?? "";
  const link = `${window.location.origin}/?ref=${code}`;
  const message = `Join me on KT5: ${link} — or press "No account? Register" and enter my referral code ${code}.`;
  return (
    <Screen title="Referral">
      <Card>
        <p className="mb-2 font-semibold">Your referral code</p>
        {failed ? <p className="text-down">The code could not be loaded. Try again in a moment.</p> : (
          <>
            <p className="mb-3 select-all font-mono text-2xl font-bold tracking-widest">{code || "…"}</p>
            <p className="mb-2 text-muted">Share this code or your link. Anyone who registers with it is recorded under your name.</p>
            <p className="mb-3 select-all break-words rounded border border-line bg-bg p-2">{message}</p>
            <div className="flex flex-wrap gap-2">
              <CopyButton text={code} label="Copy my code" />
              <CopyButton text={link} label="Copy my link" />
              <CopyButton text={message} label="Copy message" />
            </div>
          </>
        )}
      </Card>
      <Card>
        <p className="mb-2 font-semibold">People you referred{data ? `: ${data.count}` : ""}</p>
        {data && data.items.length === 0 && <p className="text-muted">Nobody has registered with your code yet.</p>}
        {data?.items.map((i, k) => (
          <div key={k} className="flex justify-between border-t border-line py-1.5"><span>{i.name}</span><span className="text-muted">{new Date(i.joined_at).toLocaleDateString()}</span></div>
        ))}
      </Card>
    </Screen>
  );
}

const QUESTIONS: [string, string][] = [
  ["How do I add funds?", "Open Funds and press Add funds (USDT). Send USDT on the network shown, then enter the amount and transaction ID. Your wallet shows rupees at 1 USDT = ₹100, so 10 USDT becomes ₹1,000. Funds appear in your main wallet after our team checks the payment."],
  ["How do I start trading with my wallet money?", "Just open a trade in any of your accounts. The margin you need is taken from your wallet automatically, and the money returns to the wallet when you have no open trades."],
  ["How do I withdraw?", "Close your open trades; the money in your trading account returns to your main wallet by itself. Then press Withdraw (USDT); ₹100 of balance pays out 1 USDT. Only the wallet balance can be withdrawn. If the request is rejected, the amount comes back."],
  ["Why was my order not accepted?", "The message in the order window or the Journal tab gives the reason, such as not enough free margin or no live price."],
  ["How do I protect my account?", "Open Profile and switch on two-step sign-in. Never share your password or codes. Our team will not ask for them."],
];

export function SupportPage() {
  const me = useSession((s) => s.me);
  const login = useTrading((s) => s.login);
  const details = `Name: ${me?.full_name ?? ""}\nClient ID: ${me?.client_id ?? ""}\nEmail: ${me?.email ?? ""}\nAccount: ${login ?? "none"}\nQuestion: `;
  return (
    <Screen title="Support">
      <Card>
        <p className="mb-2 font-semibold">Chat with us</p>
        <p className="mb-3 text-muted">The assistant answers common questions at once, and our team replies to the rest in the same chat.</p>
        <button className="btn-primary mb-4" onClick={() => useSupport.getState().setOpen(true)}>Open support chat</button>
        <p className="mb-3 text-muted">Your details, if you are asked for them. Do not include your password or any code.</p>
        <pre className="mb-3 select-all whitespace-pre-wrap rounded border border-line bg-bg p-2 font-sans">{details}</pre>
        <div className="flex flex-wrap gap-2">
          <CopyButton text={details} label="Copy my details" />
          <button className="btn" onClick={() => useUi.getState().setPage("reports")}>Open my reports</button>
        </div>
      </Card>
      <Card>
        <p className="mb-2 font-semibold">Common questions</p>
        {QUESTIONS.map(([q, a]) => (
          <details key={q} className="border-t border-line py-2">
            <summary className="cursor-pointer font-medium">{q}</summary>
            <p className="mt-1 text-muted">{a}</p>
          </details>
        ))}
      </Card>
    </Screen>
  );
}
