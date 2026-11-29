import { useState } from "react";
import { api, ApiError } from "../api/client";

export default function Login({ onDone }: { onDone(): void }) {
  const [mode, setMode] = useState<"login" | "register">("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [name, setName] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      if (mode === "register") await api.post("/api/v1/auth/register", { email, password, full_name: name });
      await api.login(email, password);
      onDone();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex h-full items-center justify-center p-4">
      <form onSubmit={submit} className="w-full max-w-sm space-y-3 rounded border border-line bg-panel p-5">
        <div>
          <h1 className="text-lg font-bold">KT5 <span className="font-normal text-muted">Web Terminal</span></h1>
          <p className="text-muted">{mode === "login" ? "Sign in to your account" : "Create a client account"}</p>
        </div>
        {mode === "register" && (
          <label className="block"><span className="mb-1 block text-muted">Full name</span>
            <input className="field" value={name} onChange={(e) => setName(e.target.value)} required autoComplete="name" />
          </label>
        )}
        <label className="block"><span className="mb-1 block text-muted">Email</span>
          <input className="field" type="email" value={email} onChange={(e) => setEmail(e.target.value)} required autoComplete="username" />
        </label>
        <label className="block"><span className="mb-1 block text-muted">Password</span>
          <input className="field" type="password" value={password} onChange={(e) => setPassword(e.target.value)} required
            minLength={mode === "register" ? 10 : 1} autoComplete={mode === "login" ? "current-password" : "new-password"} />
        </label>
        {error && <p role="alert" className="text-down">{error}</p>}
        <button className="btn-primary w-full py-1.5" disabled={busy}>
          {busy ? "Please wait…" : mode === "login" ? "Sign in" : "Register"}
        </button>
        <button type="button" className="w-full text-muted hover:text-ink"
          onClick={() => { setMode(mode === "login" ? "register" : "login"); setError(""); }}>
          {mode === "login" ? "No account? Register" : "Have an account? Sign in"}
        </button>
      </form>
    </div>
  );
}
