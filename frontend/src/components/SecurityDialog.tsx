import { useState } from "react";
import { api, ApiError } from "../api/client";
import { groupKey } from "../lib/mfa";
import { useSession, type Me } from "../store/me";
import { useUi } from "../store/ui";
import { QrCode } from "./QrCode";
import { Modal } from "./ui";

/** Switch two-step sign-in (authenticator app) on or off. */
export default function SecurityDialog() {
  const open = useUi((s) => s.security);
  const me = useSession((s) => s.me);
  if (!open || !me) return null;
  return (
    <Modal title="Two-step sign-in" onClose={() => useUi.getState().openSecurity(false)}>
      <Security me={me} />
    </Modal>
  );
}

function Security({ me }: { me: Me }) {
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [key, setKey] = useState<{ secret: string; uri: string } | null>(null);
  const [recovery, setRecovery] = useState<string[] | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const reload = async () => useSession.getState().setMe(await api.get<Me>("/api/v1/auth/me"));
  const run = (work: () => Promise<void>) => async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      await work();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const passwordField = (
    <label className="block"><span className="mb-1 block text-muted">Your password</span>
      <input className="field" type="password" autoComplete="current-password" required value={password}
        onChange={(e) => setPassword(e.target.value)} />
    </label>
  );
  const codeField = (label: string) => (
    <label className="block"><span className="mb-1 block text-muted">{label}</span>
      <input className="field" inputMode="text" autoComplete="one-time-code" required minLength={6} maxLength={32} value={code}
        onChange={(e) => setCode(e.target.value)} />
    </label>
  );
  const errorText = error && <p role="alert" className="text-down">{error}</p>;

  if (recovery) {
    return (
      <div className="space-y-3">
        <p className="text-up">Two-step sign-in is on.</p>
        <p>Save these recovery codes now. <b>They are shown only once.</b> Each one signs you in once if you lose your phone.</p>
        <pre className="select-all rounded border border-line bg-bg p-2 font-mono">{recovery.join("\n")}</pre>
        <button className="btn-primary w-full py-1.5" onClick={() => useUi.getState().openSecurity(false)}>I have saved them</button>
      </div>
    );
  }

  if (me.mfa_enabled) {
    return (
      <form className="space-y-3" onSubmit={run(async () => {
        await api.post("/api/v1/auth/mfa/disable", { password, code });
        setPassword(""); setCode("");
        await reload();
      })}>
        <p className="text-up">Two-step sign-in is on.</p>
        <p className="text-muted">To switch it off, enter your password and a code from your app (or a recovery code).</p>
        {passwordField}
        {codeField("Code")}
        {errorText}
        <button className="btn w-full py-1.5" disabled={busy}>Switch off</button>
      </form>
    );
  }

  if (!key) {
    return (
      <form className="space-y-3" onSubmit={run(async () => {
        setKey(await api.post<{ secret: string; uri: string }>("/api/v1/auth/mfa/setup", { password }));
        setPassword("");
      })}>
        <p>After switching this on, signing in needs your password <b>and</b> a code from an authenticator app on your phone
          (for example Google Authenticator or Microsoft Authenticator).</p>
        {passwordField}
        {errorText}
        <button className="btn-primary w-full py-1.5" disabled={busy}>Start setup</button>
      </form>
    );
  }

  return (
    <form className="space-y-3" onSubmit={run(async () => {
      const codes = await api.enableMfa(code);
      setRecovery(codes);
      await reload();
    })}>
      <p>1. In your authenticator app choose <b>add account → scan QR code</b>, then point the camera at this picture:</p>
      <QrCode text={key.uri} />
      <details className="text-muted">
        <summary className="cursor-pointer">Can't scan? Type a setup key instead</summary>
        <p className="mt-2">Choose <b>enter a setup key</b>, use any name such as KT5, keep the type "time based", and type:</p>
        <p className="select-all mt-2 rounded border border-line bg-bg p-2 text-center font-mono text-base text-ink">{groupKey(key.secret)}</p>
        <p className="mt-2">On this phone? <a className="underline" href={key.uri}>Open in the authenticator app</a></p>
      </details>
      <p>2. Enter the 6-digit code the app now shows.</p>
      {codeField("6-digit code")}
      {errorText}
      <button className="btn-primary w-full py-1.5" disabled={busy}>Switch on</button>
    </form>
  );
}
