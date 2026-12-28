import { useEffect, useState, type FormEvent } from "react";
import { api, type ApiError, type User } from "./api";

export function Login({ onSignedIn }: { onSignedIn: (user: User) => void }) {
  const [ready, setReady] = useState(true);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api<{ ready: boolean }>("/setup").then((r) => setReady(r.ready)).catch(() => undefined);
  }, []);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setError("");
    try {
      onSignedIn(await api<User>("/login", "POST", {
        username: form.get("username"),
        password: form.get("password"),
      }));
    } catch (exc) {
      setError((exc as ApiError).message);
      setBusy(false);
    }
  }

  return (
    <main className="login">
      <div className="login-tag">
        <h1>Bozor tahlilchisi</h1>
        <p>Raqobatchilar narxi va yangiliklari bir joyda.</p>
      </div>
      {ready ? (
        <form onSubmit={submit}>
          <label htmlFor="username">Login</label>
          <input id="username" name="username" autoComplete="username" autoCapitalize="none" required autoFocus />
          <label htmlFor="password">Parol</label>
          <input id="password" name="password" type="password" autoComplete="current-password" required />
          {error && <p className="error" role="alert">{error}</p>}
          <button className="button" disabled={busy}>{busy ? "Tekshirilmoqda..." : "Kirish"}</button>
        </form>
      ) : (
        <div className="first-step">
          <h2>Avval parol o'rnating</h2>
          <p>Loyiha papkasida terminal ochib, shu buyruqni ishga tushiring, keyin sahifani yangilang:</p>
          <code>.\.venv\Scripts\python -m analyst set-password</code>
          <button className="button" onClick={() => location.reload()}>Sahifani yangilash</button>
        </div>
      )}
    </main>
  );
}
