"use client";

import { useState, type FormEvent, type ReactNode } from "react";
import { startBrowserSession } from "../lib/browser-session";

export function SignIn({ brand, onSuccess }: { brand: ReactNode; onSuccess: () => void }) {
  const [pending, setPending] = useState(false);
  const [showPassword, setShowPassword] = useState(false);
  const [error, setError] = useState("");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending) return;
    const form = event.currentTarget;
    const fields = new FormData(form);
    const name = fields.get("name");
    const password = fields.get("password");
    if (typeof name !== "string" || typeof password !== "string") return;
    setPending(true);
    setError("");
    try {
      await startBrowserSession(name.trim(), password);
      form.reset();
      onSuccess();
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "The console could not sign you in. Try again.");
    } finally {
      setPending(false);
    }
  }

  return <main className="sign-in-shell">
    <header className="sign-in-top">{brand}</header>
    <div className="sign-in-layout">
      <section className="sign-in-context" aria-labelledby="workspace-title">
        <h2 id="workspace-title">From reported issue to verified receipt.</h2>
        <p>Review a pinned replay and see exactly what the old and fixed builds saved.</p>
        <ol className="sign-in-steps" aria-label="PatchTrial review workflow">
          <li>GitHub issue</li><li>Isolated replay</li><li>Saved receipt</li>
        </ol>
      </section>
      <section className="sign-in-panel" aria-labelledby="sign-in-title">
        <h1 id="sign-in-title">Sign in</h1>
        <p id="sign-in-help">Use the reviewer credentials provided for this private workspace.</p>
        <form onSubmit={submit} aria-describedby="sign-in-help" aria-busy={pending}>
          <div className="sign-in-field">
            <label htmlFor="reviewer-name">Reviewer name</label>
            <input id="reviewer-name" name="name" autoComplete="username" autoCapitalize="none" spellCheck={false}
              required maxLength={40} readOnly={pending} />
          </div>
          <div className="sign-in-field">
            <label htmlFor="reviewer-password">Password</label>
            <div className="sign-in-password">
              <input id="reviewer-password" type={showPassword ? "text" : "password"} name="password"
                autoComplete="current-password" autoCapitalize="none" spellCheck={false} required maxLength={64} readOnly={pending} />
              <button className="sign-in-reveal" type="button" onClick={() => setShowPassword(!showPassword)}
                aria-controls="reviewer-password" aria-label={showPassword ? "Hide password" : "Show password"}>
                {showPassword ? "Hide" : "Show"}
              </button>
            </div>
          </div>
          {error && <p className="sign-in-error" role="alert">{error}</p>}
          <button className="button primary sign-in-submit" type="submit" disabled={pending}>
            {pending ? "Signing in…" : "Sign in"}
          </button>
        </form>
        <p className="sign-in-footer">Need access? Contact your workspace administrator.</p>
      </section>
    </div>
  </main>;
}
