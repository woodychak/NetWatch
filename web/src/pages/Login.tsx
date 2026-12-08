import { useState, type FormEvent } from "react";
import { useAuth } from "../auth";
import { ErrorBox, Field } from "../components/ui";

const DEMO = [
  ["admin@netwatch.example.com", "Admin123!", "Zen IT admin"],
  ["viewer@acme.example.com", "Viewer123!", "Acme read-only"],
  ["viewer@globex.example.com", "Viewer123!", "Globex read-only"],
];

export default function Login() {
  const { login } = useAuth();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (e?: FormEvent, em = email, pw = password) => {
    e?.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await login(em, pw);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="login">
      <div className="card">
        <div className="brand" style={{ padding: "0 0 12px" }}>
          <svg width="22" height="22" viewBox="0 0 32 32" aria-hidden><circle cx="16" cy="16" r="13" fill="none" stroke="var(--accent)" strokeWidth="4" /><circle cx="16" cy="16" r="4" fill="var(--accent)" /></svg>
          NetWatch
        </div>
        <form onSubmit={submit}>
          <Field label="Email"><input type="email" autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} required autoFocus /></Field>
          <Field label="Password"><input type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required /></Field>
          <ErrorBox error={error} />
          <button disabled={busy}>{busy ? "Signing in…" : "Sign in"}</button>
        </form>
        <div className="demo-accts">
          Local demo accounts:
          <div>
            {DEMO.map(([em, pw, label]) => (
              <button key={em} type="button" className="secondary small" onClick={() => { setEmail(em); setPassword(pw); submit(undefined, em, pw); }}>{label}</button>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}
