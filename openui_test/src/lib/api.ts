import { resetAnalytics, track } from "@/lib/analytics";

/**
 * fetch wrapper for calls to the FastAPI backend (via the /api rewrite).
 * A 401 means the session expired or was revoked: go back to the login page.
 */
export const authFetch: typeof fetch = async (input, init) => {
  const response = await fetch(input, { credentials: "same-origin", ...init });
  if (response.status === 401 && typeof window !== "undefined") {
    window.location.assign("/login?expired=1");
  }
  return response;
};

export type Role = "user" | "admin" | "manager";

export type SessionUser = {
  /** Stable account key: the person's email address. */
  username: string;
  email?: string;
  display_name: string;
  role: Role | string;
  role_label?: string;
  /** What this person may do ("resource:action"), decided by the server.
   * Used here only to hide what the server would refuse anyway. */
  permissions?: string[];
  plan?: string;
  session_expires_at?: string;
};

export const ROLE_LABELS: Record<string, string> = {
  user: "User",
  admin: "Admin",
  manager: "Manager",
};

export function roleLabel(role: string | undefined | null): string {
  return (role && ROLE_LABELS[role]) || "User";
}

/** Does the signed-in person hold this permission? The server checks again on every call. */
export function can(user: Pick<SessionUser, "permissions"> | null | undefined, permission: string): boolean {
  return Boolean(user?.permissions?.includes(permission));
}

/** What the sign-in page offers (asked from the auth service; public). */
export type AuthOptions = {
  providers: string[];
  self_signup: boolean;
  passkeys: boolean;
  /** "Forgot password?" sends a reset link by email. */
  password_reset: boolean;
  /** A new address must be confirmed (emailed link) before the first password sign-in. */
  email_verification: boolean;
};

export async function fetchAuthOptions(): Promise<AuthOptions> {
  const response = await fetch("/api/auth/onboarding/providers", { cache: "no-store" });
  const data = (response.ok ? await response.json() : {}) as Partial<AuthOptions>;
  return {
    providers: data.providers ?? [],
    self_signup: Boolean(data.self_signup),
    passkeys: Boolean(data.passkeys),
    password_reset: Boolean(data.password_reset),
    email_verification: Boolean(data.email_verification),
  };
}

export async function fetchCurrentUser(): Promise<SessionUser | null> {
  const response = await fetch("/api/session", { credentials: "same-origin" });
  if (!response.ok) return null;
  const data = (await response.json()) as { user: SessionUser };
  return data.user;
}

/** Browser-side choices (selected dataset, project, model, panels) belong to
 * the person who made them: forget them when that person signs out. */
export function clearLocalPreferences(): void {
  try {
    const keys: string[] = [];
    for (let index = 0; index < window.localStorage.length; index += 1) {
      const key = window.localStorage.key(index);
      if (key && (key.startsWith("qc-") || (key.startsWith("queryable-") && key !== "queryable-chat-theme"))) {
        keys.push(key);
      }
    }
    keys.forEach((key) => window.localStorage.removeItem(key));
  } catch {
    // Storage blocked: nothing to clear.
  }
}

export async function logout(): Promise<void> {
  track("logout");
  resetAnalytics();
  try {
    await fetch("/api/auth/sign-out", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
  } finally {
    clearLocalPreferences();
    window.location.assign("/login");
  }
}

/** Error text from a FastAPI error body ({detail: {message}} or {error: {message}}). */
export async function errorMessage(response: Response, fallback: string): Promise<string> {
  try {
    const body = await response.json();
    return body?.detail?.message ?? body?.error?.message ?? body?.message ?? fallback;
  } catch {
    return fallback;
  }
}
