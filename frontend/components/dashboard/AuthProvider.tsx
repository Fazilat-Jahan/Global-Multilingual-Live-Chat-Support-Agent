"use client";

import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";

import { ApiError, LOGIN_PATH, authApi, type StaffMe } from "@/lib/api";
import { Spinner } from "./ui";

interface AuthState {
  me: StaffMe;
  isAdmin: boolean;
  refresh: () => Promise<void>;
  signOut: () => Promise<void>;
}

const AuthContext = createContext<AuthState | null>(null);

export function useAuth(): AuthState {
  const value = useContext(AuthContext);
  if (!value) throw new Error("useAuth must be used inside <AuthProvider>");
  return value;
}

/**
 * Client-side guard for the staff area. It only decides what to *show*;
 * every API route checks the session and role on the server (spec 18.5).
 */
export function AuthProvider({ children }: { children: ReactNode }) {
  const [me, setMe] = useState<StaffMe | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setMe(await authApi.me());
      setError(null);
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) {
        const here = window.location.pathname + window.location.search;
        window.location.replace(`${LOGIN_PATH}?next=${encodeURIComponent(here)}`);
        return;
      }
      setError(err instanceof ApiError ? err.message : "Something went wrong. Please try again.");
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const signOut = useCallback(async () => {
    try {
      await authApi.logout();
    } finally {
      window.location.replace(LOGIN_PATH);
    }
  }, []);

  if (error) {
    return (
      <main className="flex min-h-screen flex-col items-center justify-center gap-3 p-6 text-sm text-gray-700">
        <p role="alert">{error}</p>
        <button className="rounded-md border px-3 py-1.5 hover:bg-gray-50" onClick={() => void load()}>
          Try again
        </button>
      </main>
    );
  }
  if (!me) {
    return (
      <main className="flex min-h-screen items-center justify-center">
        <Spinner label="Checking your session…" />
      </main>
    );
  }
  return (
    <AuthContext.Provider value={{ me, isAdmin: me.role === "admin", refresh: load, signOut }}>
      {children}
    </AuthContext.Provider>
  );
}
