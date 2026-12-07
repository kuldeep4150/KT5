import { useEffect, useState } from "react";
import { api, ApiError } from "../api/client";
import { mobileProblem } from "../lib/signup";
import { AuthChart, AuthFeatures, AuthTicker, useQuotes } from "./AuthMarket";
import { Icon, type IconName } from "./Icon";
import Logo from "./Logo";

const why = (e: unknown) => (e instanceof ApiError ? e.message.replace(/^Value error, /, "") : String(e));
const TITLES = { login: "Welcome back", register: "Open your account", verify: "Check your email", activate: "Activate your ID" };
const LINES = { login: "Sign in to your account", register: "Create a client account", verify: "Enter the code we emailed to you", activate: "Use the ID and code we gave you, then choose a password" };
const ACTIONS = { login: "Sign in", register: "Register", verify: "Confirm email", activate: "Set password" };

export default function Login({ onDone }: { onDone(): void }) {
  const [mode, setMode] = useState<"login" | "register" | "verify" | "activate">(() => (new URLSearchParams(window.location.search).get("ref") ? "register" : "login"));
  const [phone, setPhone] = useState("");
  // a link such as https://site/?ref=ABCD2345 fills in the referral code and opens the sign-up form
  const [refCode, setRefCode] = useState(() => (new URLSearchParams(window.location.search).get("ref") ?? "").replace(/[^A-Za-z0-9]/g, "").slice(0, 16).toUpperCase());
  const [mailCode, setMailCode] = useState("");
  const [clientId, setClientId] = useState("");
  const [activation, setActivation] = useState("");
  const [notice, setNotice] = useState("");
  const [wait, setWait] = useState(0); // seconds until another code may be asked for
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [name, setName] = useState("");
  const [code, setCode] = useState("");
  const [needCode, setNeedCode] = useState(false); // the password was right and a second step is on
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [visible, setVisible] = useState(false);
  const quotes = useQuotes();

  useEffect(() => {
    if (wait <= 0) return;
    const timer = setTimeout(() => setWait(wait - 1), 1000);
    return () => clearTimeout(timer);
  }, [wait]);

  const go = (next: "login" | "register" | "verify" | "activate") => {
    setMode(next);
    setError("");
    setNotice("");
    setNeedCode(false);
    setCode("");
    setMailCode("");
  };

  const resend = async () => {
    setError("");
    try {
      await api.post("/api/v1/auth/verify-email/resend", { email, password });
      setNotice(`We sent a 6-digit code to ${email}.`);
      setWait(60);
    } catch (err) {
      // a code sent moments ago is still good
      if (err instanceof ApiError && err.code === "CODE_TOO_SOON") setNotice(`Use the code already sent to ${email}.`);
      else setError(why(err));
    }
  };

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (mode === "register" && mobileProblem(phone)) return setError(mobileProblem(phone));
    setBusy(true);
    setError("");
    try {
      if (mode === "register") {
        const made = await api.post<{ verification_required: boolean; email_sent: boolean }>(
          "/api/v1/auth/register", { email, password, full_name: name, phone, ...(refCode ? { referral_code: refCode } : {}) });
        if (made.verification_required) {
          go("verify");
          if (made.email_sent) {
            setNotice(`We sent a 6-digit code to ${email}.`);
            setWait(60);
          } else setError("The email could not be sent. Press Send a new code in a moment.");
          return;
        }
      }
      if (mode === "verify") await api.post("/api/v1/auth/verify-email", { email, password, code: mailCode });
      if (mode === "activate") {
        await api.post("/api/v1/auth/activate", { client_id: Number(clientId), code: activation, password });
        await api.login(clientId, password);
        onDone();
        return;
      }
      await api.login(email, password, needCode ? code : undefined);
      onDone();
    } catch (err) {
      if (err instanceof ApiError && err.code === "MFA_REQUIRED") setNeedCode(true);
      else if (err instanceof ApiError && err.code === "EMAIL_NOT_VERIFIED") {
        go("verify");
        await resend();
      } else setError(why(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="authpage flex h-full flex-col overflow-auto">
      <AuthTicker quotes={quotes} />
      <header className="flex items-center gap-3 px-5 py-4 lg:px-10">
        <Logo height={44} surface="dark" />
        <span className="hidden text-lg font-bold sm:inline"><span className="font-normal text-muted">Web Terminal</span></span>
      </header>

      <main className="mx-auto grid w-full max-w-6xl flex-1 content-center items-center gap-8 px-5 pb-6 lg:grid-cols-[1.25fr_1fr] lg:px-10">
        <section className="order-2 space-y-5 lg:order-1" aria-label="Markets">
          <div>
            {quotes.length > 0 && (
              <span className="glass mb-3 inline-flex items-center gap-2 rounded-full px-3 py-1 text-[12px] font-semibold">
                <span className="h-2 w-2 animate-pulse rounded-full bg-up" />Live market prices
              </span>
            )}
            <h2 className="text-3xl font-extrabold leading-tight sm:text-5xl">
              Trade <span className="gradient-text">Forex, Metals &amp; Crypto</span> in one place
            </h2>
            <p className="mt-3 max-w-xl text-sm text-muted">Live charts, fast orders and your funds in one wallet, right in your browser.</p>
          </div>
          <AuthChart quotes={quotes} />
          <AuthFeatures />
        </section>

        <form onSubmit={submit} className="glass order-1 w-full max-w-md justify-self-center space-y-4 rounded-2xl p-6 shadow-2xl sm:p-8 lg:order-2">
          <div className="flex justify-center"><Logo height={64} surface="dark" /></div>
          <div>
            <h1 className="text-2xl font-bold">{TITLES[mode]}</h1>
            <p className="mt-1 text-[13px] text-muted">{LINES[mode]}</p>
          </div>
          {mode === "register" && (
            <Field label="Full name" icon="user">
              <input className="auth-field" value={name} onChange={(e) => setName(e.target.value)} required autoComplete="name" />
            </Field>
          )}
          {mode === "verify" ? (
            <>
              {notice && <p role="status" className="rounded-lg border border-accent/40 bg-accent/10 px-3 py-2 text-[13px]">{notice}</p>}
              <Field label="6-digit code" icon="lock">
                <input className="auth-field text-lg font-bold tracking-[0.4em]" value={mailCode} required autoFocus inputMode="numeric"
                  autoComplete="one-time-code" pattern="[0-9]{6}" maxLength={6}
                  onChange={(e) => setMailCode(e.target.value.replace(/\D/g, ""))} />
              </Field>
              <p className="text-[12px] text-muted">The code works for 10 minutes. If you can't find the email, look in your spam folder.</p>
            </>
          ) : (<>
          {mode === "register" && (
            <Field label="Mobile number (with country code)" icon="phone">
              <input className="auth-field" type="tel" value={phone} onChange={(e) => { setPhone(e.target.value); setError(""); }} required
                autoComplete="tel" inputMode="tel" maxLength={24} placeholder="+91 98765 43210" />
            </Field>
          )}
          {mode === "register" && (
            <Field label="Referral code (optional)" icon="user">
              <input className="auth-field uppercase" value={refCode} maxLength={16} autoCapitalize="characters"
                onChange={(e) => { setRefCode(e.target.value.replace(/[^A-Za-z0-9]/g, "").toUpperCase()); setError(""); }} />
            </Field>
          )}
          {mode === "activate" ? (<>
            <Field label="Client ID" icon="user">
              <input className="auth-field" value={clientId} required inputMode="numeric" pattern="[0-9]{4,12}" maxLength={12}
                onChange={(e) => { setClientId(e.target.value.replace(/\D/g, "")); setError(""); }} />
            </Field>
            <Field label="Activation code" icon="lock">
              <input className="auth-field uppercase tracking-widest" value={activation} required maxLength={16} autoCapitalize="characters"
                onChange={(e) => { setActivation(e.target.value.replace(/[^A-Za-z0-9]/g, "").toUpperCase()); setError(""); }} />
            </Field>
          </>) : (
          <Field label={mode === "login" ? "Email or Client ID" : "Email"} icon="mail">
            <input className="auth-field" type={mode === "login" ? "text" : "email"} value={email} required autoComplete="username"
              onChange={(e) => { setEmail(e.target.value); setNeedCode(false); setCode(""); }} />
          </Field>)}
          <div className="relative">
            <Field label="Password" icon="lock">
              <input className="auth-field pr-11" type={visible ? "text" : "password"} value={password} onChange={(e) => setPassword(e.target.value)} required
                minLength={mode === "register" || mode === "activate" ? 10 : 1} autoComplete={mode === "login" ? "current-password" : "new-password"} />
            </Field>
            {/* outside the label, so pressing it never counts as a click on the box */}
            <button type="button" aria-pressed={visible} aria-label="Show password" title={visible ? "Hide password" : "Show password"}
              onClick={() => setVisible(!visible)} className={`absolute bottom-3 right-3 ${visible ? "text-accent" : "text-muted hover:text-ink"}`}>
              <Icon name="eye" size={18} />
            </button>
          </div>
          {(mode === "register" || mode === "activate") && <p className="text-[12px] text-muted">Use at least 10 characters.</p>}
          {needCode && (
            <Field label="Code from your authenticator app (or a recovery code)" icon="lock">
              <input className="auth-field" value={code} onChange={(e) => setCode(e.target.value)} required autoFocus maxLength={32}
                autoComplete="one-time-code" />
            </Field>
          )}
          </>)}
          {error && <p role="alert" className="rounded-lg border border-down/50 bg-down/10 px-3 py-2 text-[13px] text-down">{error}</p>}
          <button className="brand-gradient w-full rounded-xl py-3 text-sm font-bold text-white transition hover:brightness-110 disabled:opacity-60" disabled={busy}>
            {busy ? "Please wait…" : ACTIONS[mode]}
          </button>
          {mode === "verify" && (
            <button type="button" className="w-full text-[13px] font-semibold text-accent disabled:text-muted" disabled={wait > 0 || busy}
              onClick={() => void resend()}>
              {wait > 0 ? `Send a new code in ${wait}s` : "Send a new code"}
            </button>
          )}
          {mode === "login" && (
            <button type="button" className="w-full text-[13px] text-muted hover:text-ink" onClick={() => go("activate")}>
              Got an ID from us? <b className="text-accent">Activate ID</b>
            </button>
          )}
          <button type="button" className="w-full text-[13px] text-muted hover:text-ink"
            onClick={() => go(mode === "login" ? "register" : "login")}>
            {mode === "login" ? <>No account? <b className="text-accent">Register</b></>
              : mode === "register" ? <>Have an account? <b className="text-accent">Sign in</b></> : <>Back to <b className="text-accent">Sign in</b></>}
          </button>
        </form>
      </main>

      <footer className="px-5 pb-4 text-center text-[11px] text-muted lg:px-10">
        Risk warning: trading leveraged products carries a high risk of losing money. Trade only with money you can afford to lose.
      </footer>
    </div>
  );
}

function Field({ label, icon, children }: { label: string; icon: IconName; children: React.ReactNode }) {
  return (
    <label className="block">
      <span className="mb-1.5 block text-[12px] font-medium text-muted">{label}</span>
      <span className="relative block">
        <span className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-muted"><Icon name={icon} size={18} /></span>
        {children}
      </span>
    </label>
  );
}
