"use client";

import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Suspense, useState, type FormEvent } from "react";

import { Alert, AuthCard, Button, Field, TextInput } from "@/components/dashboard/ui";
import { ApiError, authApi } from "@/lib/api";

/** Only same-site dashboard paths are followed after login (no open redirect). */
function safeNext(value: string | null): string {
  return value && value.startsWith("/dashboard") && !value.startsWith("//") ? value : "/dashboard";
}

function LoginForm() {
  const params = useSearchParams();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await authApi.login(email.trim(), password);
      window.location.assign(safeNext(params?.get("next") ?? null));
    } catch (err) {
      if (err instanceof ApiError && err.code === "LOGIN_LOCKED") {
        const minutes = Math.max(1, Math.ceil((err.retryAfterSeconds ?? 900) / 60));
        setError(`Too many failed attempts. Try again in about ${minutes} minute${minutes === 1 ? "" : "s"}.`);
      } else if (err instanceof ApiError && err.status === 422) {
        setError("Enter a valid email address and your password.");
      } else {
        setError(err instanceof ApiError ? err.message : "Something went wrong. Please try again.");
      }
      setBusy(false);
    }
  }

  return (
    <form onSubmit={onSubmit} className="space-y-4" noValidate>
      {params?.get("reset") === "1" ? <Alert kind="success">Password updated. Sign in with your new password.</Alert> : null}
      {error ? <Alert>{error}</Alert> : null}
      <Field label="Email" htmlFor="email">
        <TextInput id="email" type="email" autoComplete="username" required value={email} onChange={(e) => setEmail(e.target.value)} />
      </Field>
      <Field label="Password" htmlFor="password">
        <TextInput
          id="password"
          type="password"
          autoComplete="current-password"
          required
          value={password}
          onChange={(e) => setPassword(e.target.value)}
        />
      </Field>
      <Button type="submit" className="w-full" disabled={busy || !email || !password}>
        {busy ? "Signing in…" : "Sign in"}
      </Button>
      <p className="text-center text-sm">
        <Link href="/dashboard/forgot-password" className="text-brand-700 hover:underline">
          Forgot your password?
        </Link>
      </p>
    </form>
  );
}

export default function LoginPage() {
  return (
    <AuthCard title="Sign in to the support dashboard">
      <Suspense>
        <LoginForm />
      </Suspense>
    </AuthCard>
  );
}
