"use client";

import { ArrowRight, Lock, MailCheck } from "lucide-react";
import { useEffect, useId, useState, type FormEvent } from "react";
import { useSystemThemeMode } from "@openuidev/react-ui";

import { MIN_PASSWORD, PasswordField } from "@/components/auth-screen";
import { clearLocalPreferences, errorMessage, roleLabel } from "@/lib/api";
import { markLogin, track } from "@/lib/analytics";
import { useLocalStorage } from "@/lib/use-browser";

/**
 * One-time links:
 *   /invite#<token>               create your account (shared or emailed by an administrator)
 *   /reset-password#<token>       choose a new password (link issued by an administrator)
 *   /reset-password?token=<token> choose a new password ("Forgot password?" email, Better Auth)
 * A token in the URL fragment never reaches a server log. Either kind is sent
 * once in a POST body and removed from the address bar straight away.
 */

export type OnboardingKind = "invite" | "reset";

/** `email` is set when the invite was sent to one address: only that address can accept it. */
type InviteInfo = { name: string; role: string; expires_at: string; email?: string | null };
type ResetInfo = { email: string; expires_at: string };

async function post(path: string, body: unknown): Promise<Response> {
  return fetch(path, {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export function OnboardingScreen({ kind }: { kind: OnboardingKind }) {
  const ids = useId();
  const systemMode = useSystemThemeMode();
  const [savedTheme] = useLocalStorage("queryable-chat-theme");
  const theme = savedTheme === "dark" || savedTheme === "light" ? savedTheme : systemMode;

  // Read once on mount (this screen only renders in the browser, see ClientOnly).
  const [link] = useState(() => {
    if (typeof window === "undefined") return { token: "", emailed: false, failed: false };
    const query = new URLSearchParams(window.location.search);
    const fragment = window.location.hash.replace(/^#/, "").trim();
    // "Forgot password?" emails arrive as ?token=... (or ?error=... when the link was bad).
    const emailed = kind === "reset" && !fragment && (query.has("token") || query.has("error"));
    return { token: fragment || (emailed ? query.get("token") ?? "" : ""), emailed, failed: emailed && !query.get("token") };
  });
  const { token, emailed } = link;
  const [invite, setInvite] = useState<InviteInfo | null>(null);
  const [reset, setReset] = useState<ResetInfo | null>(() => (emailed && token ? { email: "", expires_at: "" } : null));
  const [linkError, setLinkError] = useState(() =>
    link.failed ? "This reset link is invalid, used or expired."
      : token ? "" : kind === "reset" ? "This link is incomplete." : "This link is incomplete. Ask your administrator for a new one.");
  const [checking, setChecking] = useState(Boolean(token) && !emailed);
  const [verifyEmail, setVerifyEmail] = useState("");

  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [done, setDone] = useState(false);

  useEffect(() => {
    // Keep the token out of the address bar, history and screenshots.
    window.history.replaceState(null, "", window.location.pathname);
    if (!token || emailed) return;
    const value = token;
    const path = kind === "invite" ? "/api/auth/onboarding/invite" : "/api/auth/onboarding/reset";
    post(path, { token: value })
      .then(async (response) => {
        if (!response.ok) {
          setLinkError(await errorMessage(response, "This link is invalid, used or expired. Ask your administrator for a new one."));
          return;
        }
        const data = await response.json();
        if (kind === "invite") {
          setInvite(data as InviteInfo);
          setName((data as InviteInfo).name);
          if ((data as InviteInfo).email) setEmail((data as InviteInfo).email ?? "");
        } else {
          setReset(data as ResetInfo);
        }
      })
      .catch(() => setLinkError("The server is unreachable right now. Please try again in a minute."))
      .finally(() => setChecking(false));
  }, [kind, token, emailed]);

  const validate = (): string => {
    if (kind === "invite" && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.trim())) return "Enter a valid email address.";
    if (password.length < MIN_PASSWORD) return `Use at least ${MIN_PASSWORD} characters for your password.`;
    if (password !== confirm) return "The two passwords don't match.";
    return "";
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (submitting) return;
    const problem = validate();
    if (problem) {
      setError(problem);
      return;
    }
    setError("");
    setSubmitting(true);
    try {
      const response = kind === "invite"
        ? await post("/api/auth/onboarding/accept", { token, email: email.trim().toLowerCase(), password, name: name.trim() })
        : emailed
          ? await post("/api/auth/reset-password", { token, newPassword: password })
          : await post("/api/auth/onboarding/reset", { token, password });
      if (!response.ok) {
        if (emailed && response.status === 400) {
          const body = (await response.clone().json().catch(() => ({}))) as { code?: string };
          if (body.code === "INVALID_TOKEN") {
            setLinkError("This reset link is invalid, used or expired.");
            return;
          }
        }
        setError(await errorMessage(response, kind === "invite" ? "Could not create your account." : "Could not set your password."));
        return;
      }
      clearLocalPreferences();
      if (kind === "invite") {
        const result = (await response.json().catch(() => ({}))) as { verify_email?: boolean; email?: string };
        if (result.verify_email) {
          // The address still has to be confirmed: a link was emailed to it.
          setVerifyEmail(result.email ?? email.trim().toLowerCase());
          return;
        }
        // With emailed sign-in codes the first sign-in still needs the code:
        // the sign-in page sends it and asks for it. Otherwise open the app.
        markLogin("invite");
        window.location.assign("/");
        return;
      }
      track("password_reset_completed", { link: emailed ? "email" : "admin" });
      setDone(true);
    } catch {
      setError("The server is unreachable right now. Please try again in a minute.");
    } finally {
      setSubmitting(false);
    }
  };

  const title = kind === "invite" ? "Set up your account" : "Choose a new password";
  const ready = kind === "invite" ? Boolean(invite) : Boolean(reset);

  return (
    <main className="qc-app auth auth-pro auth-x" data-theme={theme}>
      <div className="auth-x__backdrop" aria-hidden="true"><span className="auth-x__grid" /></div>
      <div className="auth-pro__column">
        <a className="auth-pro__brand" href="/login">
          <img src={theme === "dark" ? "/queryable-logo-dark.svg" : "/queryable-logo-light.svg"} alt="" width={36} height={36} />
          <span>Queryable <span className="auth-brand__accent">Chatbot</span></span>
        </a>

        <section className="auth-pro__card auth-x__card" aria-labelledby={`${ids}-title`}>
          {verifyEmail && <span className="auth-x__badge"><MailCheck size={14} aria-hidden="true" /> Link sent</span>}
          <h1 id={`${ids}-title`} className="auth-pro__title">{verifyEmail ? "Check your email" : done ? "Password updated" : title}</h1>

          {checking && <p className="auth-pro__subtitle" role="status">Checking your link…</p>}

          {!checking && linkError && (
            <>
              <p className="auth-pro__alert auth-pro__alert--error" role="alert">{linkError}</p>
              {kind === "reset" && emailed ? (
                <div className="auth-pro__form">
                  <a className="auth-pro__submit" href="/forgot-password">Send a new link <ArrowRight size={16} /></a>
                </div>
              ) : null}
              <p className="auth-pro__help"><a href="/login">Go to sign-in</a></p>
            </>
          )}

          {verifyEmail && (
            <>
              <p className="auth-pro__subtitle">
                Your account is created. We sent a link to <b>{verifyEmail}</b>; open it to confirm your address and sign in.
              </p>
              <p className="auth-pro__help"><a href="/login">Go to sign-in</a></p>
            </>
          )}

          {done && (
            <>
              <p className="auth-pro__subtitle">Your new password is saved and your other sessions were signed out.</p>
              <div className="auth-pro__form">
                <a className="auth-pro__submit" href="/login">Sign in <ArrowRight size={16} /></a>
              </div>
            </>
          )}

          {!checking && !linkError && ready && !done && !verifyEmail && (
            <>
              <p className="auth-pro__subtitle">
                {kind === "invite" && invite
                  ? <>You were invited as <b>{roleLabel(invite.role)}</b>. {invite.email ? "Choose" : "Enter your email address and choose"} a password only you know.</>
                  : reset?.email ? <>Set a new password for <b>{reset.email}</b>.</> : <>Choose a new password for your account. Your other devices will be signed out.</>}
              </p>
              {error && <p className="auth-pro__alert auth-pro__alert--error" role="alert">{error}</p>}
              <form className="auth-pro__form" onSubmit={submit} noValidate>
                {kind === "invite" && (
                  <>
                    <div className="auth-field">
                      <label className="auth-label" htmlFor={`${ids}-name`}>Full name</label>
                      <input id={`${ids}-name`} className="auth-input" autoComplete="name" maxLength={80}
                        value={name} onChange={(event) => setName(event.target.value)} />
                    </div>
                    <div className="auth-field">
                      <label className="auth-label" htmlFor={`${ids}-email`}>Work email</label>
                      <input id={`${ids}-email`} className="auth-input" type="email" autoComplete="email" autoCapitalize="none"
                        spellCheck={false} autoFocus={!invite?.email} required placeholder="name@company.com"
                        readOnly={Boolean(invite?.email)} aria-describedby={invite?.email ? `${ids}-email-hint` : undefined}
                        value={email} onChange={(event) => setEmail(event.target.value)} />
                      {invite?.email && <p id={`${ids}-email-hint`} className="auth-hint">This invitation was sent to this address.</p>}
                    </div>
                  </>
                )}
                <PasswordField id={`${ids}-password`} label="Password" value={password} onChange={setPassword}
                  autoComplete="new-password" hint={`At least ${MIN_PASSWORD} characters.`} meter />
                <PasswordField id={`${ids}-confirm`} label="Confirm password" value={confirm} onChange={setConfirm}
                  autoComplete="new-password" />
                <button className="auth-pro__submit" type="submit" disabled={submitting || !password || !confirm || (kind === "invite" && !email)}>
                  {submitting ? "Saving…" : kind === "invite" ? "Create account" : "Save password"}
                  {!submitting && <ArrowRight size={16} />}
                </button>
              </form>
            </>
          )}
        </section>

        <footer className="auth-pro__footer">
          <Lock size={12} aria-hidden="true" />
          <span>This link works once. Never share your password with anyone.</span>
        </footer>
      </div>
    </main>
  );
}
