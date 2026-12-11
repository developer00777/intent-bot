"use client";

import { ArrowRight, CircleAlert, CircleCheck, Lock, MailWarning } from "lucide-react";
import { useEffect, useId, useState, type FormEvent } from "react";
import { useSystemThemeMode } from "@openuidev/react-ui";

import { SSO_ERRORS } from "@/components/auth-screen";
import { clearLocalPreferences, fetchCurrentUser } from "@/lib/api";
import { clearLoginMark, markLogin, track } from "@/lib/analytics";
import { useLocalStorage } from "@/lib/use-browser";

/**
 * Pages a person lands on from an emailed link or a failed sign-in:
 *   /verify-email   after "Confirm email address" (success, or the link was bad)
 *   /auth-error     after a single sign-on attempt that did not complete
 * Both only read what the auth service already decided; nothing is trusted from the URL
 * except which message to show.
 */

function Shell({ titleId, footer, children }: { titleId: string; footer: string; children: React.ReactNode }) {
  const systemMode = useSystemThemeMode();
  const [savedTheme] = useLocalStorage("queryable-chat-theme");
  const theme = savedTheme === "dark" || savedTheme === "light" ? savedTheme : systemMode;
  return (
    <main className="qc-app auth auth-pro auth-x" data-theme={theme}>
      <div className="auth-x__backdrop" aria-hidden="true"><span className="auth-x__grid" /></div>
      <div className="auth-pro__column">
        <a className="auth-pro__brand" href="/login">
          <img src={theme === "dark" ? "/queryable-logo-dark.svg" : "/queryable-logo-light.svg"} alt="" width={36} height={36} />
          <span>Queryable <span className="auth-brand__accent">Chatbot</span></span>
        </a>
        <section className="auth-pro__card auth-x__card" aria-labelledby={titleId}>{children}</section>
        <footer className="auth-pro__footer">
          <Lock size={12} aria-hidden="true" />
          <span>{footer}</span>
        </footer>
      </div>
    </main>
  );
}

/** ?error=... from the address bar, read once and then removed from it. */
function useLinkError(): string {
  const [error] = useState(() =>
    typeof window === "undefined" ? "" : new URLSearchParams(window.location.search).get("error") ?? "");
  useEffect(() => {
    if (window.location.search) window.history.replaceState(null, "", window.location.pathname);
  }, []);
  return error;
}

export function VerifyEmailScreen() {
  const ids = useId();
  const linkError = useLinkError();
  const [state, setState] = useState<"checking" | "signed-in" | "verified" | "failed">(linkError ? "failed" : "checking");
  const [email, setEmail] = useState("");
  const [busy, setBusy] = useState(false);
  const [sent, setSent] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (linkError) {
      track("email_verification_failed", { reason: "bad_link" });
      return;
    }
    let live = true;
    // A good link signs the person in; the session tells us it worked.
    fetchCurrentUser()
      .then((user) => {
        if (!live) return;
        track("email_verification_success", { signed_in: Boolean(user) });
        setState(user ? "signed-in" : "verified");
      })
      .catch(() => { if (live) setState("verified"); });
    return () => { live = false; };
  }, [linkError]);

  const resend = async (event: FormEvent) => {
    event.preventDefault();
    if (busy) return;
    const value = email.trim().toLowerCase();
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(value)) {
      setError("Enter a valid email address.");
      return;
    }
    setBusy(true);
    setError("");
    try {
      const response = await fetch("/api/auth/send-verification-email", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email: value, callbackURL: "/verify-email" }),
      });
      if (response.status === 429) setError("Too many requests. Please wait a minute and try again.");
      else if (!response.ok && response.status >= 500) setError("The service is unreachable right now. Please try again in a minute.");
      else setSent(true); // the same answer whether or not the address has an account
    } catch {
      setError("The service is unreachable right now. Please try again in a minute.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <Shell titleId={`${ids}-title`} footer="Verification links work once and expire after an hour.">
      {state === "checking" && (
        <>
          <h1 id={`${ids}-title`} className="auth-pro__title">Confirming your email…</h1>
          <p className="auth-pro__subtitle" role="status">One moment.</p>
        </>
      )}

      {(state === "signed-in" || state === "verified") && (
        <>
          <span className="auth-x__badge auth-x__badge--ok"><CircleCheck size={14} aria-hidden="true" /> Verified</span>
          <h1 id={`${ids}-title`} className="auth-pro__title">Your email is confirmed</h1>
          <p className="auth-pro__subtitle">
            {state === "signed-in" ? "You're signed in. Your workspace is ready." : "Sign in to open your workspace."}
          </p>
          <div className="auth-pro__form">
            {state === "signed-in" ? (
              <button type="button" className="auth-pro__submit" onClick={() => { markLogin("email_link"); clearLocalPreferences(); window.location.assign("/"); }}>Open Queryable Chatbot <ArrowRight size={16} /></button>
            ) : (
              <a className="auth-pro__submit" href="/login">Sign in <ArrowRight size={16} /></a>
            )}
          </div>
        </>
      )}

      {state === "failed" && (
        <>
          <span className="auth-x__badge auth-x__badge--warn"><MailWarning size={14} aria-hidden="true" /> Link not accepted</span>
          <h1 id={`${ids}-title`} className="auth-pro__title">This link didn&apos;t work</h1>
          <p className="auth-pro__subtitle">
            It was already used, or it expired. Enter your email address and we&apos;ll send a new one.
          </p>
          {error && <p className="auth-pro__alert auth-pro__alert--error" role="alert">{error}</p>}
          {sent ? (
            <>
              <p className="auth-pro__alert" role="status">If that address has an account waiting to be confirmed, a new link is on its way.</p>
              <p className="auth-pro__help"><a href="/login">Back to sign in</a></p>
            </>
          ) : (
            <form className="auth-pro__form" onSubmit={resend} noValidate>
              <div className="auth-field">
                <label className="auth-label" htmlFor={`${ids}-email`}>Email</label>
                <input id={`${ids}-email`} className="auth-input" type="email" inputMode="email" autoComplete="email"
                  autoCapitalize="none" spellCheck={false} autoFocus required placeholder="name@company.com"
                  value={email} onChange={(event) => setEmail(event.target.value)} />
              </div>
              <button className="auth-pro__submit" type="submit" disabled={busy || !email}>
                {busy ? "Sending…" : "Send a new link"}
                {!busy && <ArrowRight size={16} />}
              </button>
              <p className="auth-pro__help"><a href="/login">Back to sign in</a></p>
            </form>
          )}
        </>
      )}
    </Shell>
  );
}

export function AuthErrorScreen() {
  const ids = useId();
  const code = useLinkError();
  const message = SSO_ERRORS[code] ?? SSO_ERRORS[code.toLowerCase()]
    ?? "Sign-in didn't complete. Nothing was changed on your account. Please try again.";
  useEffect(() => {
    clearLoginMark();
    track("login_failed", { method: "sso", reason: SSO_ERRORS[code] || SSO_ERRORS[code.toLowerCase()] ? code.toLowerCase().slice(0, 40) : "other" });
  }, [code]);
  return (
    <Shell titleId={`${ids}-title`} footer="Encrypted connection · Your data stays private to you">
      <span className="auth-x__badge auth-x__badge--warn"><CircleAlert size={14} aria-hidden="true" /> Sign-in stopped</span>
      <h1 id={`${ids}-title`} className="auth-pro__title">We couldn&apos;t sign you in</h1>
      <p className="auth-pro__alert auth-pro__alert--error" role="alert">{message}</p>
      <div className="auth-pro__form">
        <a className="auth-pro__submit" href="/login">Back to sign in <ArrowRight size={16} /></a>
      </div>
      <p className="auth-pro__help">Still stuck? <a href="/forgot-password">Reset your password</a> or ask your administrator.</p>
    </Shell>
  );
}
