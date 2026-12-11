"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";
import { Check, Fingerprint, KeyRound, LogOut, Monitor, Smartphone, Trash2 } from "lucide-react";

import { errorMessage } from "@/lib/api";

/**
 * Settings → Security (Better Auth accounts only).
 *
 *  - Password: change it (optionally signing out every other device), or set
 *    one when the account was created with Google / Microsoft sign-in.
 *  - Signed-in devices: every active session; sign one out, or all others.
 *  - Passkeys (only with PASSKEYS=true): sign in with fingerprint, face or the
 *    device PIN. Each passkey is tied to this site and to one device/account.
 *
 * All calls go straight to the auth service (/api/auth/*) with the session cookie.
 */

type Passkey = { id: string; name?: string | null; createdAt?: string; deviceType?: string };
type Device = { id: string; token: string; userAgent?: string | null; ipAddress?: string | null; createdAt?: string; expiresAt?: string };

function describeDevice(agent?: string | null) {
  const ua = agent ?? "";
  const browser = /Edg\//.test(ua) ? "Edge" : /OPR\//.test(ua) ? "Opera" : /Chrome\//.test(ua) ? "Chrome" : /Firefox\//.test(ua) ? "Firefox"
    : /Safari\//.test(ua) ? "Safari" : "";
  const os = /Windows/.test(ua) ? "Windows" : /iPhone|iPad/.test(ua) ? "iPhone / iPad" : /Android/.test(ua) ? "Android"
    : /Mac OS X/.test(ua) ? "Mac" : /Linux/.test(ua) ? "Linux" : "";
  const mobile = /iPhone|iPad|Android|Mobile/.test(ua);
  return { label: [browser, os].filter(Boolean).join(" on ") || "Unknown device", mobile };
}

async function auth(path: string, init?: { method?: string; body?: unknown }) {
  const response = await fetch(`/api/auth${path}`, {
    method: init?.method ?? "GET",
    credentials: "same-origin",
    cache: "no-store",
    headers: init?.body === undefined ? undefined : { "Content-Type": "application/json" },
    body: init?.body === undefined ? undefined : JSON.stringify(init.body),
  });
  if (!response.ok) throw new Error(await errorMessage(response, "Something went wrong. Please try again."));
  const text = await response.text();
  return text ? JSON.parse(text) : null;
}

function Status({ error, ok }: { error: string; ok: string }) {
  if (error) return <p className="qc-set-status qc-set-status--error" role="alert">{error}</p>;
  if (ok) return <p className="qc-set-status" role="status"><Check size={13} /> {ok}</p>;
  return null;
}

export function SecurityTab() {
  const [passkeys, setPasskeys] = useState<Passkey[]>([]);
  const [passkeysOn, setPasskeysOn] = useState(false);
  const [loadError, setLoadError] = useState("");

  const [keyState, setKeyState] = useState({ error: "", ok: "" });
  const [busy, setBusy] = useState("");

  // Password and devices
  const [hasPassword, setHasPassword] = useState<boolean | null>(null);
  const [pwOpen, setPwOpen] = useState(false);
  const [currentPw, setCurrentPw] = useState("");
  const [newPw, setNewPw] = useState("");
  const [signOutOthers, setSignOutOthers] = useState(true);
  const [pwState, setPwState] = useState({ error: "", ok: "" });
  const [devices, setDevices] = useState<Device[]>([]);
  const [currentId, setCurrentId] = useState("");
  const [deviceState, setDeviceState] = useState({ error: "", ok: "" });

  const load = useCallback(async () => {
    try {
      const session = await auth("/get-session");
      setCurrentId(session?.session?.id ?? "");
      setHasPassword(Boolean((await auth("/onboarding/password"))?.has_password));
      setDevices((await auth("/list-sessions")) ?? []);
      const features = await auth("/onboarding/providers");
      const on = Boolean(features?.passkeys);
      setPasskeysOn(on);
      setPasskeys(on ? (await auth("/passkey/list-user-passkeys")) ?? [] : []);
      setLoadError("");
    } catch (err) {
      setLoadError((err as Error).message);
    }
  }, []);

  useEffect(() => {
    void load(); // eslint-disable-line react-hooks/set-state-in-effect -- loads remote state once
  }, [load]);

  const addPasskey = async () => {
    setBusy("passkey");
    setKeyState({ error: "", ok: "" });
    try {
      const { startRegistration } = await import("@simplewebauthn/browser");
      const options = await auth("/passkey/generate-register-options");
      const attestation = await startRegistration({ optionsJSON: options });
      const name = `${navigator.platform || "This device"} · ${new Date().toLocaleDateString()}`;
      await auth("/passkey/verify-registration", { method: "POST", body: { response: attestation, name } });
      setKeyState({ error: "", ok: "Passkey added. Next time choose “Sign in with a passkey”." });
      await load();
    } catch (err) {
      const name = (err as { name?: string })?.name;
      setKeyState({
        error: name === "NotAllowedError" || name === "AbortError" ? "Cancelled." :
          name === "InvalidStateError" ? "This device already has a passkey for your account." : (err as Error).message,
        ok: "",
      });
    } finally {
      setBusy("");
    }
  };

  const removePasskey = async (key: Passkey) => {
    if (!window.confirm(`Remove the passkey "${key.name || "Passkey"}"? You can add it again later.`)) return;
    setBusy("passkey");
    try {
      await auth("/passkey/delete-passkey", { method: "POST", body: { id: key.id } });
      setKeyState({ error: "", ok: "Passkey removed." });
      await load();
    } catch (err) {
      setKeyState({ error: (err as Error).message, ok: "" });
    } finally {
      setBusy("");
    }
  };

  const savePassword = async (event: FormEvent) => {
    event.preventDefault();
    setBusy("password");
    try {
      if (hasPassword) {
        await auth("/change-password", { method: "POST", body: { currentPassword: currentPw, newPassword: newPw, revokeOtherSessions: signOutOthers } });
        setPwState({ error: "", ok: signOutOthers ? "Password changed. Other devices were signed out." : "Password changed." });
      } else {
        await auth("/onboarding/password", { method: "POST", body: { password: newPw } });
        setPwState({ error: "", ok: "Password set. You can now sign in with your email and this password too." });
      }
      setPwOpen(false);
      setCurrentPw("");
      setNewPw("");
      await load();
    } catch (err) {
      setPwState({ error: (err as Error).message, ok: "" });
    } finally {
      setBusy("");
    }
  };

  const signOutDevice = async (device: Device) => {
    setBusy("devices");
    try {
      await auth("/revoke-session", { method: "POST", body: { token: device.token } });
      setDeviceState({ error: "", ok: "That device was signed out." });
      await load();
    } catch (err) {
      setDeviceState({ error: (err as Error).message, ok: "" });
    } finally {
      setBusy("");
    }
  };

  const signOutOtherDevices = async () => {
    if (!window.confirm("Sign out every other device? This one stays signed in.")) return;
    setBusy("devices");
    try {
      await auth("/revoke-other-sessions", { method: "POST", body: {} });
      setDeviceState({ error: "", ok: "All other devices were signed out." });
      await load();
    } catch (err) {
      setDeviceState({ error: (err as Error).message, ok: "" });
    } finally {
      setBusy("");
    }
  };

  if (loadError) return <p className="qc-set-status qc-set-status--error" role="alert">{loadError}</p>;

  return (
    <>
      <section className="qc-set-card">
        <div className="qc-sec-head">
          <span className={`qc-sec-icon ${hasPassword ? "is-on" : ""}`}><KeyRound size={18} /></span>
          <div>
            <h3 className="qc-set-card__title">Password</h3>
            <p className="qc-sec-text">
              {hasPassword === null ? "Checking…" : hasPassword
                ? "You sign in with your email and this password."
                : "You sign in with single sign-on. You can also set a password."}
            </p>
          </div>
          {!pwOpen && hasPassword !== null && (
            <button type="button" className="qc-ghost-button" onClick={() => { setPwOpen(true); setPwState({ error: "", ok: "" }); }}>
              {hasPassword ? "Change password" : "Set a password"}
            </button>
          )}
        </div>
        {pwOpen && (
          <form className="qc-set-form" onSubmit={savePassword}>
            {hasPassword && (
              <>
                <label htmlFor="qc-sec-current">Current password</label>
                <input id="qc-sec-current" className="qc-input" type="password" autoComplete="current-password" autoFocus
                  value={currentPw} onChange={(e) => setCurrentPw(e.target.value)} />
              </>
            )}
            <label htmlFor="qc-sec-new">New password (10+ characters)</label>
            <input id="qc-sec-new" className="qc-input" type="password" autoComplete="new-password" autoFocus={!hasPassword} minLength={10}
              value={newPw} onChange={(e) => setNewPw(e.target.value)} />
            {hasPassword && (
              <label className="qc-sec-check">
                <input type="checkbox" checked={signOutOthers} onChange={(e) => setSignOutOthers(e.target.checked)} /> Sign out my other devices
              </label>
            )}
            <div className="qc-sec-actions">
              <button className="qc-primary-button" type="submit" disabled={newPw.length < 10 || (hasPassword === true && !currentPw) || busy === "password"}>Save</button>
              <button className="qc-ghost-button" type="button" onClick={() => setPwOpen(false)}>Cancel</button>
            </div>
          </form>
        )}
        <Status {...pwState} />
      </section>

      <section className="qc-set-card">
        <div className="qc-sec-head">
          <span className="qc-sec-icon is-on"><Monitor size={18} /></span>
          <div>
            <h3 className="qc-set-card__title">Signed-in devices</h3>
            <p className="qc-sec-text">Where your account is signed in right now. Sign out anything you don&apos;t recognise.</p>
          </div>
          {devices.length > 1 && (
            <button type="button" className="qc-ghost-button qc-ghost-button--danger" onClick={() => void signOutOtherDevices()} disabled={busy === "devices"}>
              <LogOut size={13} /> Sign out others
            </button>
          )}
        </div>
        {devices.length > 0 && (
          <ul className="qc-sec-list">
            {devices.map((device) => {
              const { label, mobile } = describeDevice(device.userAgent);
              const here = device.id === currentId;
              return (
                <li key={device.id}>
                  {mobile ? <Smartphone size={15} aria-hidden="true" /> : <Monitor size={15} aria-hidden="true" />}
                  <span>{label}{here && <strong className="qc-sec-here"> · This device</strong>}</span>
                  <small>{device.createdAt ? `since ${new Date(device.createdAt).toLocaleString()}` : ""}</small>
                  {!here && (
                    <button type="button" className="qc-icon-button" aria-label={`Sign out ${label}`} title="Sign out"
                      onClick={() => void signOutDevice(device)} disabled={busy === "devices"}><LogOut size={14} /></button>
                  )}
                </li>
              );
            })}
          </ul>
        )}
        <Status {...deviceState} />
      </section>

      {passkeysOn && <section className="qc-set-card">
        <div className="qc-sec-head">
          <span className={`qc-sec-icon ${passkeys.length ? "is-on" : ""}`}><Fingerprint size={18} /></span>
          <div>
            <h3 className="qc-set-card__title">Passkeys</h3>
            <p className="qc-sec-text">Sign in with your fingerprint, face or device PIN. Nothing to type and nothing to phish.</p>
          </div>
          <button type="button" className="qc-primary-button" onClick={() => void addPasskey()} disabled={busy === "passkey"}>
            {busy === "passkey" ? "Waiting…" : "Add passkey"}
          </button>
        </div>
        {passkeys.length > 0 && (
          <ul className="qc-sec-list">
            {passkeys.map((key) => (
              <li key={key.id}>
                <Fingerprint size={15} aria-hidden="true" />
                <span>{key.name || "Passkey"}</span>
                <small>{key.createdAt ? new Date(key.createdAt).toLocaleDateString() : ""}</small>
                <button type="button" className="qc-icon-button" aria-label={`Remove ${key.name || "passkey"}`} title="Remove"
                  onClick={() => void removePasskey(key)}><Trash2 size={14} /></button>
              </li>
            ))}
          </ul>
        )}
        <Status {...keyState} />
      </section>}
    </>
  );
}
