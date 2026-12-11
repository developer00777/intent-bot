"use client";

import { ArrowLeft, ArrowRight, Eye, EyeOff, Fingerprint, Lock, MailCheck, Moon, Sun } from "lucide-react";
import { useEffect, useId, useState, type FormEvent } from "react";
import { useSearchParams } from "next/navigation";
import { useSystemThemeMode } from "@openuidev/react-ui";

import { clearLocalPreferences, errorMessage, fetchAuthOptions } from "@/lib/api";
import { markLogin, track } from "@/lib/analytics";
import { useLocalStorage } from "@/lib/use-browser";

/**
 * Sign-in, sign-up and "forgot password" (Better Auth, see auth-service/).
 *
 *  - Email + password: a normal sign-in, no emailed link. (Only when the
 *    operator sets EMAIL_VERIFICATION=true must a new address first be
 *    confirmed with an emailed link.)
 *  - "Continue with Google / Microsoft" and passkeys, shown only when
 *    configured on the auth service.
 *  - "Forgot password?" emails a single-use link. The answer is the same
 *    whether or not the address has an account.
 *
 * Which of these are offered comes from the auth service; nothing here decides
 * who may sign in.
 */

export type AuthMode = "signin" | "signup" | "forgot";
type SsoProvider = "google" | "microsoft";

export const MIN_PASSWORD = 10;

const BACKEND_DOWN_LOCAL =
  "The backend isn't running. Start it with start.ps1 (or: uvicorn backend.main:app --reload) and refresh.";
const BACKEND_DOWN_HOSTED = "The service is unreachable right now. Please wait a minute and refresh this page.";
const BACKEND_WAKING = "Starting the service. This can take up to a minute after a quiet period…";
const MONGO_DOWN_LOCAL =
  "MongoDB isn't running, so sign-in can't work yet. Run scripts\\start-mongodb.ps1, then refresh this page.";
const MONGO_DOWN_HOSTED = "The database is unreachable right now. Please try again in a few minutes.";

/* A sleeping hosted backend needs ~30–60 s to start, so retry before giving up. */
const HEALTH_RETRY_MS = 4_000;
const HEALTH_MAX_WAIT_MS = 90_000;

/* Messages for errors returned to /auth-error?error=... (or /login?error=...) after single sign-on. */
export const SSO_ERRORS: Record<string, string> = {
  signup_disabled: "There is no account for that email address yet.",
  "signup disabled": "There is no account for that email address yet.",
  unable_to_link_account:
    "That account's email address isn't verified by the provider, so it can't be used here. Sign in with your password instead.",
  email_does_not_match: "The provider returned a different email address than your account's.",
  account_already_linked_to_different_user: "That sign-in is already connected to another account.",
  email_not_found: "The provider didn't share an email address. Sign in with your password instead.",
  email_not_verified: "Your email address isn't verified with that provider.",
  banned: "This account is suspended. Contact your administrator.",
  account_not_linked: "An account with that email address already exists. Sign in with your password, then connect the provider in Settings.",
  access_denied: "Sign-in was cancelled.",
};

function isLocalHost(): boolean {
  if (typeof window === "undefined") return false;
  return ["localhost", "127.0.0.1", "::1", "[::1]"].includes(window.location.hostname);
}

function backendDownMessage(): string {
  return isLocalHost() ? BACKEND_DOWN_LOCAL : BACKEND_DOWN_HOSTED;
}

function mongoDownMessage(): string {
  return isLocalHost() ? MONGO_DOWN_LOCAL : MONGO_DOWN_HOSTED;
}

function GoogleLogo() {
  return (
    <svg width="18" height="18" viewBox="0 0 48 48" aria-hidden="true">
      <path fill="#FFC107" d="M43.6 20.5H42V20H24v8h11.3C33.7 32.7 29.2 36 24 36c-6.6 0-12-5.4-12-12s5.4-12 12-12c3.1 0 5.8 1.2 7.9 3.1l5.7-5.7C34 6.1 29.3 4 24 4 12.9 4 4 12.9 4 24s8.9 20 20 20 20-8.9 20-20c0-1.3-.1-2.4-.4-3.5z" />
      <path fill="#FF3D00" d="m6.3 14.7 6.6 4.8C14.7 15.1 19 12 24 12c3.1 0 5.8 1.2 7.9 3.1l5.7-5.7C34 6.1 29.3 4 24 4 16.3 4 9.7 8.3 6.3 14.7z" />
      <path fill="#4CAF50" d="M24 44c5.2 0 9.9-2 13.4-5.2l-6.2-5.2C29.2 35.1 26.7 36 24 36c-5.2 0-9.6-3.3-11.3-7.9l-6.5 5C9.5 39.6 16.2 44 24 44z" />
      <path fill="#1976D2" d="M43.6 20.5H42V20H24v8h11.3c-.8 2.2-2.2 4.2-4.1 5.6l6.2 5.2C37 39.2 44 34 44 24c0-1.3-.1-2.4-.4-3.5z" />
    </svg>
  );
}

function MicrosoftLogo() {
  return (
    <svg width="18" height="18" viewBox="0 0 21 21" aria-hidden="true">
      <rect x="1" y="1" width="9" height="9" fill="#F25022" />
      <rect x="11" y="1" width="9" height="9" fill="#7FBA00" />
      <rect x="1" y="11" width="9" height="9" fill="#00A4EF" />
      <rect x="11" y="11" width="9" height="9" fill="#FFB900" />
    </svg>
  );
}

const SSO_LABELS: Record<SsoProvider, { label: string; logo: React.ReactNode }> = {
  google: { label: "Continue with Google", logo: <GoogleLogo /> },
  microsoft: { label: "Continue with Microsoft", logo: <MicrosoftLogo /> },
};

/** A rough guide for the person choosing a password; the server enforces the real minimum. */
export function passwordStrength(password: string): { score: 0 | 1 | 2 | 3 | 4; label: string } {
  if (!password) return { score: 0, label: "" };
  if (password.length < MIN_PASSWORD) return { score: 1, label: `Too short: ${MIN_PASSWORD - password.length} more character${MIN_PASSWORD - password.length === 1 ? "" : "s"}` };
  const kinds = [/[a-z]/, /[A-Z]/, /\d/, /[^A-Za-z0-9]/].filter((re) => re.test(password)).length;
  const repeats = /^(.)\1+$/.test(password) || /^(0123456789|1234567890|abcdefghij|qwertyuiop)/i.test(password);
  if (repeats || kinds === 1) return { score: 2, label: "Weak: mix letters, numbers and symbols" };
  if (password.length >= 16 || (kinds >= 3 && password.length >= 12)) return { score: 4, label: "Strong" };
  return { score: 3, label: "Good" };
}

export function PasswordField({
  id,
  label,
  value,
  onChange,
  autoComplete,
  hint,
  aside,
  meter = false,
}: {
  id: string;
  label: string;
  value: string;
  onChange: (value: string) => void;
  autoComplete: string;
  hint?: string;
  aside?: React.ReactNode;
  /** Show the strength meter (new passwords only). */
  meter?: boolean;
}) {
  const [visible, setVisible] = useState(false);
  return (
    <div className="auth-field">
      <div className="auth-label-row">
        <label className="auth-label" htmlFor={id}>{label}</label>
        {aside}
      </div>
      <div className="auth-password">
        <input
          id={id}
          className="auth-input"
          type={visible ? "text" : "password"}
          autoComplete={autoComplete}
          required
          value={value}
          onChange={(event) => onChange(event.target.value)}
          aria-describedby={hint ? `${id}-hint` : undefined}
        />
        <button
          type="button"
          className="auth-reveal"
          onClick={() => setVisible((current) => !current)}
          aria-label={visible ? "Hide password" : "Show password"}
        >
          {visible ? <EyeOff size={17} /> : <Eye size={17} />}
        </button>
      </div>
      {meter && value && (
        <div className="auth-meter" data-score={passwordStrength(value).score} role="status" aria-live="polite">
          <span className="auth-meter__bar" aria-hidden="true"><i /><i /><i /><i /></span>
          <span className="auth-meter__label">{passwordStrength(value).label}</span>
        </div>
      )}
      {hint && <p id={`${id}-hint`} className="auth-hint">{hint}</p>}
    </div>
  );
}

type Step = "password" | "forgot" | "forgot-sent" | "verify";

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
const RESEND_SECONDS = 30;

function maskEmail(email: string): string {
  const [user, domain] = email.split("@");
  if (!domain) return email;
  return `${user.slice(0, 2)}${"•".repeat(Math.max(1, Math.min(6, user.length - 2)))}@${domain}`;
}

function postJson(url: string, body: unknown) {
  return fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    credentials: "same-origin",
    body: JSON.stringify(body),
  });
}

export function AuthScreen({ initialMode }: { initialMode: AuthMode }) {
  const params = useSearchParams();
  const ids = useId();
  const systemMode = useSystemThemeMode();
  const [savedTheme, setSavedTheme] = useLocalStorage("queryable-chat-theme");
  const theme = savedTheme === "dark" || savedTheme === "light" ? savedTheme : systemMode;

  // What the auth service offers (filled in on load).
  const [selfSignup, setSelfSignup] = useState(false);
  const [resetByEmail, setResetByEmail] = useState(false);
  const [verifyEmails, setVerifyEmails] = useState(false);
  const [passkeysOn, setPasskeysOn] = useState(false);
  const [passkeySupported, setPasskeySupported] = useState(false);
  const [ssoProviders, setSsoProviders] = useState<SsoProvider[]>([]);

  // Where the person is in the flow.
  const [step, setStep] = useState<Step>(initialMode === "forgot" ? "forgot" : "password");
  const [mode, setMode] = useState<AuthMode>(initialMode === "signup" ? "signup" : "signin");

  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState(() => {
    const value = params.get("error");
    return value ? SSO_ERRORS[value] ?? "Single sign-on didn't complete. Please try again." : "";
  });
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [redirecting, setRedirecting] = useState<SsoProvider | null>(null);
  const [serviceIssue, setServiceIssue] = useState("");
  const [forgot, setForgot] = useState(false);
  const [cooldown, setCooldown] = useState(0);

  const expired = params.get("expired") === "1";
  const canSignUp = selfSignup;
  const isSignup = step === "password" && mode === "signup" && canSignUp;
  const cleanEmail = email.trim().toLowerCase();

  const failMessage = (response: Response, fallback: string) =>
    errorMessage(response, response.status >= 500 ? backendDownMessage() : fallback);

  // Declared before the effect below, which removes the query string it reads.
  useEffect(() => {
    track("login_page_viewed", { mode: initialMode, expired: new URLSearchParams(window.location.search).has("expired") });
  }, [initialMode]);

  useEffect(() => {
    // Drop ?error= / ?expired= from the address bar once read.
    if (window.location.search) window.history.replaceState(null, "", window.location.pathname);

    fetchAuthOptions()
      .then((data) => {
        setSsoProviders(data.providers.filter((p): p is SsoProvider => p === "google" || p === "microsoft"));
        setSelfSignup(data.self_signup);
        setPasskeysOn(data.passkeys);
        setResetByEmail(data.password_reset);
        setVerifyEmails(data.email_verification);
        if (!data.self_signup) setMode("signin");
      })
      .catch(() => setSsoProviders([]));

    // Say up front which service is down instead of failing on submit. A
    // hosted backend may be cold-starting, so keep retrying for a while.
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const started = Date.now();
    const checkHealth = async () => {
      try {
        const response = await fetch("/api/health", { cache: "no-store" });
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const health = (await response.json()) as { mongodb?: string };
        if (!cancelled) setServiceIssue(health.mongodb === "ok" ? "" : mongoDownMessage());
      } catch {
        if (cancelled) return;
        if (isLocalHost() || Date.now() - started >= HEALTH_MAX_WAIT_MS) {
          setServiceIssue(backendDownMessage());
          return;
        }
        setServiceIssue(BACKEND_WAKING);
        timer = setTimeout(checkHealth, HEALTH_RETRY_MS);
      }
    };
    void checkHealth();
    import("@simplewebauthn/browser")
      .then(({ browserSupportsWebAuthn }) => { if (!cancelled) setPasskeySupported(browserSupportsWebAuthn()); })
      .catch(() => undefined);
    return () => {
      cancelled = true;
      if (timer) clearTimeout(timer);
    };
  }, []);

  useEffect(() => {
    if (cooldown <= 0) return;
    const timer = setTimeout(() => setCooldown((value) => value - 1), 1000);
    return () => clearTimeout(timer);
  }, [cooldown]);

  const go = (next: Step) => {
    setStep(next);
    setError("");
    setNotice("");
    setPassword("");
    setConfirm("");
    setForgot(false);
  };

  const switchMode = (next: "signin" | "signup") => {
    setMode(next);
    setError("");
    setPassword("");
    setConfirm("");
    window.history.replaceState(null, "", next === "signup" ? "/signup" : "/login");
  };

  // ---------------- Forgot password and email verification ----------------

  const openForgot = () => {
    if (!resetByEmail) {
      setForgot((value) => !value);
      return;
    }
    go("forgot");
    window.history.replaceState(null, "", "/forgot-password");
  };

  const backToSignIn = () => {
    go("password");
    setMode("signin");
    window.history.replaceState(null, "", "/login");
  };

  const requestReset = async (event?: FormEvent) => {
    event?.preventDefault();
    if (busy) return;
    if (!EMAIL_RE.test(cleanEmail)) {
      setError("Enter a valid email address.");
      return;
    }
    setBusy(true);
    setError("");
    try {
      const response = await postJson("/api/auth/request-password-reset", { email: cleanEmail, redirectTo: "/reset-password" });
      if (!response.ok) {
        setError(response.status === 429
          ? "Too many requests. Please wait a minute and try again."
          : response.status === 404
            ? "Password reset by email isn't available. Ask your administrator for a password link."
            : await failMessage(response, "We couldn't send the email right now. Please try again."));
        return;
      }
      // The same answer whether or not the address has an account.
      track("password_reset_requested");
      setStep("forgot-sent");
      setCooldown(RESEND_SECONDS);
    } catch {
      setError(backendDownMessage());
    } finally {
      setBusy(false);
    }
  };

  const resendVerification = async () => {
    if (busy || cooldown > 0) return;
    setBusy(true);
    setError("");
    try {
      const response = await postJson("/api/auth/send-verification-email", { email: cleanEmail, callbackURL: "/verify-email" });
      if (!response.ok) {
        setError(response.status === 429
          ? "Too many requests. Please wait a minute and try again."
          : await failMessage(response, "We couldn't send the email right now. Please try again."));
        return;
      }
      track("email_verification_sent", { resend: true });
      setCooldown(RESEND_SECONDS);
      setNotice("We sent the link again.");
    } catch {
      setError(backendDownMessage());
    } finally {
      setBusy(false);
    }
  };

  const finish = (method: "password" | "passkey" | "signup" = "password") => {
    markLogin(method);
    // A different person may have used this browser before.
    clearLocalPreferences();
    window.location.assign("/");
  };

  // ---------------- Email + password ----------------

  const validatePassword = (): string => {
    if (!EMAIL_RE.test(cleanEmail)) return "Enter a valid email address.";
    if (!isSignup) return "";
    if (password.length < MIN_PASSWORD) return `Use at least ${MIN_PASSWORD} characters for your password.`;
    if (password !== confirm) return "The two passwords don't match.";
    return "";
  };

  const signInWithPassword = async () => {
    const response = await postJson("/api/auth/sign-in/email", { email: cleanEmail, password, callbackURL: "/verify-email" });
    if (!response.ok) {
      const body = (await response.clone().json().catch(() => ({}))) as { code?: string };
      if (body.code === "EMAIL_NOT_VERIFIED") {
        // The password was right; the address still has to be confirmed. A fresh link was just emailed.
        track("email_verification_sent", { resend: false });
        setPassword("");
        setConfirm("");
        setStep("verify");
        setCooldown(RESEND_SECONDS);
        return;
      }
      track("login_failed", { method: "password", status: response.status, reason: body.code === "ACCOUNT_LOCKED" ? "locked" : "rejected" });
      setError(await failMessage(response, "Incorrect email or password."));
      if (response.status === 503) setServiceIssue("");
      return;
    }
    finish();
  };

  const submitPassword = async (event: FormEvent) => {
    event.preventDefault();
    if (busy) return;
    const problem = validatePassword();
    if (problem) {
      setError(problem);
      return;
    }
    setError("");
    setBusy(true);
    try {
      if (isSignup) {
        const response = await postJson("/api/auth/sign-up/email", {
          email: cleanEmail, password, name: name.trim() || cleanEmail.split("@")[0], callbackURL: "/verify-email",
        });
        if (!response.ok) {
          setError(await failMessage(response, "Could not create your account."));
          return;
        }
        const result = (await response.json().catch(() => ({}))) as { token?: string | null };
        track("signup_success", { verification_required: !result.token && verifyEmails });
        if (result.token) {
          finish("signup");
          return;
        }
        if (verifyEmails) {
          // No session until the emailed link is used.
          setPassword("");
          setConfirm("");
          setStep("verify");
          setCooldown(RESEND_SECONDS);
          return;
        }
        // Account created without a session: sign in.
      }
      await signInWithPassword();
    } catch {
      setError(backendDownMessage());
    } finally {
      setBusy(false);
    }
  };

  // ---------------- Single sign-on and passkeys ----------------

  const signInWith = async (sso: SsoProvider) => {
    if (redirecting) return;
    setError("");
    setRedirecting(sso);
    try {
      const response = await postJson("/api/auth/sign-in/social", { provider: sso, callbackURL: "/", errorCallbackURL: "/auth-error" });
      const body = (await response.json().catch(() => ({}))) as { url?: string; message?: string };
      if (!response.ok || !body.url) {
        track("login_failed", { method: "sso", provider: sso, reason: "unavailable" });
        setError(body.message ?? "Single sign-on is unavailable right now.");
        setRedirecting(null);
        return;
      }
      markLogin("sso");
      clearLocalPreferences();
      window.location.assign(body.url); // the provider's sign-in page
    } catch {
      setError(backendDownMessage());
      setRedirecting(null);
    }
  };

  const signInWithPasskey = async () => {
    if (busy) return;
    setError("");
    setBusy(true);
    try {
      const { startAuthentication } = await import("@simplewebauthn/browser");
      const options = await fetch("/api/auth/passkey/generate-authenticate-options", { credentials: "same-origin", cache: "no-store" });
      if (!options.ok) throw new Error(await errorMessage(options, "Passkey sign-in is unavailable right now."));
      const assertion = await startAuthentication({ optionsJSON: await options.json() });
      const response = await postJson("/api/auth/passkey/verify-authentication", { response: assertion });
      if (!response.ok) throw new Error(await errorMessage(response, "That passkey isn't registered for an account here."));
      finish("passkey");
    } catch (problem) {
      const errorName = (problem as { name?: string })?.name;
      track("login_failed", { method: "passkey", reason: errorName === "NotAllowedError" || errorName === "AbortError" ? "cancelled" : "rejected" });
      if (errorName === "NotAllowedError" || errorName === "AbortError") setError("Passkey sign-in was cancelled.");
      else setError(problem instanceof Error ? problem.message : "Passkey sign-in failed.");
    } finally {
      setBusy(false);
    }
  };

  // ---------------- Render ----------------

  const nextTheme = theme === "dark" ? "light" : "dark";
  const onEntry = step === "password";
  const showSso = ssoProviders.length > 0 && onEntry;
  const showPasskey = passkeysOn && passkeySupported && onEntry && !isSignup;
  const linkStep = step === "forgot-sent" || step === "verify";

  const title = linkStep ? "Check your email"
    : step === "forgot" ? "Forgot your password?"
      : isSignup ? "Create your account"
        : "Welcome back";
  const subtitle = step === "forgot-sent" ? `If ${maskEmail(cleanEmail)} has an account, a link to choose a new password is on its way. It works once and expires soon.`
    : step === "verify" ? `We sent a link to ${maskEmail(cleanEmail)}. Open it to confirm your address and finish signing in.`
      : step === "forgot" ? "Enter your email address and we'll send you a link to choose a new one."
        : isSignup ? "Your own private workspace. Upload data and start asking questions."
          : "Continue to Queryable Chatbot";

  return (
    <main className="qc-app auth auth-pro auth-x" data-theme={theme}>
      <div className="auth-x__backdrop" aria-hidden="true"><span className="auth-x__grid" /></div>

      <button
        type="button"
        className="qc-icon-button auth-pro__theme"
        onClick={() => setSavedTheme(nextTheme)}
        aria-label={`Switch to ${nextTheme} mode`}
        title={`Switch to ${nextTheme} mode`}
      >
        {theme === "dark" ? <Sun size={16} /> : <Moon size={16} />}
      </button>

      <div className="auth-pro__column">
        <a className="auth-pro__brand" href="/login">
          <img src={theme === "dark" ? "/queryable-logo-dark.svg" : "/queryable-logo-light.svg"} alt="" width={36} height={36} />
          <span>Queryable <span className="auth-brand__accent">Chatbot</span></span>
        </a>

        <section className="auth-pro__card auth-x__card" aria-labelledby={`${ids}-title`}>
          {linkStep && <span className="auth-x__badge"><MailCheck size={14} aria-hidden="true" /> Link sent</span>}
          <h1 id={`${ids}-title`} className="auth-pro__title">{title}</h1>
          <p className="auth-pro__subtitle">{subtitle}</p>

          {step === "password" && canSignUp && (
            <div className="auth-x__segment" role="tablist" aria-label="Account">
              <button type="button" role="tab" aria-selected={!isSignup} onClick={() => switchMode("signin")}>Sign in</button>
              <button type="button" role="tab" aria-selected={isSignup} onClick={() => switchMode("signup")}>Create account</button>
              <span className="auth-x__segment-thumb" data-right={isSignup ? "1" : "0"} aria-hidden="true" />
            </div>
          )}

          {serviceIssue && !error && <p className="auth-pro__alert auth-pro__alert--warn" role="status">{serviceIssue}</p>}
          {expired && !error && !serviceIssue && onEntry && (
            <p className="auth-pro__alert" role="status">Your session ended. Please sign in again.</p>
          )}
          {error && <p className="auth-pro__alert auth-pro__alert--error" role="alert">{error}</p>}
          {forgot && !error && step === "password" && (
            <p className="auth-pro__alert" role="status">
              Ask your administrator for a password link. It lets you choose a new password once and signs out your other devices.
            </p>
          )}

          {(showSso || showPasskey) && (
            <>
              <div className="auth-pro__sso">
                {showSso && ssoProviders.map((sso) => (
                  <button key={sso} type="button" className="auth-pro__sso-button" onClick={() => void signInWith(sso)} disabled={Boolean(redirecting)}>
                    {SSO_LABELS[sso].logo}
                    <span>{redirecting === sso ? "Redirecting…" : SSO_LABELS[sso].label}</span>
                  </button>
                ))}
                {showPasskey && (
                  <button type="button" className="auth-pro__sso-button" onClick={() => void signInWithPasskey()} disabled={busy}>
                    <Fingerprint size={18} aria-hidden="true" />
                    <span>Sign in with a passkey</span>
                  </button>
                )}
              </div>
              <div className="auth-pro__divider" role="separator"><span>or</span></div>
            </>
          )}

          {step === "forgot" && (
            <form className="auth-pro__form" onSubmit={requestReset} noValidate>
              <div className="auth-field">
                <label className="auth-label" htmlFor={`${ids}-forgot-email`}>Email</label>
                <input id={`${ids}-forgot-email`} className="auth-input" type="email" inputMode="email" autoComplete="email"
                  autoCapitalize="none" spellCheck={false} autoFocus required placeholder="name@company.com"
                  value={email} onChange={(event) => setEmail(event.target.value)} />
              </div>
              <button className="auth-pro__submit" type="submit" disabled={busy || !email}>
                {busy ? "Sending link…" : "Send reset link"}
                {!busy && <ArrowRight size={16} />}
              </button>
              <button type="button" className="auth-x__back auth-x__center" onClick={backToSignIn}>
                <ArrowLeft size={14} aria-hidden="true" /> Back to sign in
              </button>
            </form>
          )}

          {linkStep && (
            <div className="auth-pro__form">
              {notice && !error && <p className="auth-pro__alert" role="status">{notice}</p>}
              <ul className="auth-x__steps">
                <li>Open the email from Queryable Chatbot.</li>
                <li>{step === "verify" ? "Click “Confirm email address”." : "Click “Choose a new password”."}</li>
                <li>Nothing there? Check spam, then send it again.</li>
              </ul>
              <div className="auth-x__row">
                <button type="button" className="auth-x__back" onClick={backToSignIn}>
                  <ArrowLeft size={14} aria-hidden="true" /> Back to sign in
                </button>
                <button type="button" className="auth-pro__hint-link" disabled={cooldown > 0 || busy}
                  onClick={() => void (step === "verify" ? resendVerification() : requestReset())}>
                  {cooldown > 0 ? `Send again in ${cooldown}s` : "Send again"}
                </button>
              </div>
            </div>
          )}

          {step === "password" && (
            <>
              <form className="auth-pro__form" onSubmit={submitPassword} noValidate>
                {isSignup && (
                  <div className="auth-field">
                    <label className="auth-label" htmlFor={`${ids}-name`}>
                      Full name <span className="auth-optional">optional</span>
                    </label>
                    <input id={`${ids}-name`} className="auth-input" autoComplete="name" value={name}
                      onChange={(event) => setName(event.target.value)} />
                  </div>
                )}
                <div className="auth-field">
                  <label className="auth-label" htmlFor={`${ids}-username`}>Email</label>
                  <input
                    id={`${ids}-username`}
                    className="auth-input"
                    type="email"
                    inputMode="email"
                    autoComplete="email"
                    autoCapitalize="none"
                    spellCheck={false}
                    autoFocus
                    required
                    placeholder="name@company.com"
                    value={email}
                    onChange={(event) => setEmail(event.target.value)}
                  />
                </div>
                <PasswordField
                  id={`${ids}-password`}
                  label="Password"
                  value={password}
                  onChange={setPassword}
                  autoComplete={isSignup ? "new-password" : "current-password"}
                  hint={isSignup ? `At least ${MIN_PASSWORD} characters.` : undefined}
                  meter={isSignup}
                  aside={!isSignup ? (
                    <button type="button" className="auth-pro__hint-link" onClick={openForgot} aria-expanded={resetByEmail ? undefined : forgot}>
                      Forgot password?
                    </button>
                  ) : undefined}
                />
                {isSignup && (
                  <PasswordField id={`${ids}-confirm`} label="Confirm password" value={confirm} onChange={setConfirm} autoComplete="new-password" />
                )}
                <button className="auth-pro__submit" type="submit" disabled={busy || !email || !password || (isSignup && !confirm)}>
                  {busy ? (isSignup ? "Creating account…" : "Signing in…") : isSignup ? "Create account" : "Sign in"}
                  {!busy && <ArrowRight size={16} />}
                </button>
              </form>
              <p className="auth-pro__help">
                {!canSignUp
                  ? "No account yet? Ask your administrator for an invite link."
                  : isSignup
                    ? <>Already have an account? <button type="button" onClick={() => switchMode("signin")}>Sign in</button></>
                    : <>New here? <button type="button" onClick={() => switchMode("signup")}>Create an account</button></>}
              </p>
            </>
          )}
        </section>

        <footer className="auth-pro__footer">
          <Lock size={12} aria-hidden="true" />
          <span>Encrypted connection · Your data stays private to you</span>
        </footer>
      </div>
    </main>
  );
}
