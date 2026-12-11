"use client";

import { createContext, useCallback, useContext } from "react";

import type { SessionUser } from "@/lib/api";

/**
 * The signed-in person, shared with every page inside the app shell.
 *
 * `useCan()` answers "may this person do X?" from the permission list the
 * server sent with the session. It only decides what to SHOW: every API call
 * is checked again on the server, which is the authority.
 */
const SessionContext = createContext<SessionUser | null>(null);

export const SessionProvider = SessionContext.Provider;

export function useSessionUser(): SessionUser | null {
  return useContext(SessionContext);
}

export function useCan(): (permission: string) => boolean {
  const user = useContext(SessionContext);
  return useCallback((permission: string) => Boolean(user?.permissions?.includes(permission)), [user]);
}
