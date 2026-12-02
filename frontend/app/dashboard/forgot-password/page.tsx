"use client";

import Link from "next/link";
import { useState, type FormEvent } from "react";

import { Alert, AuthCard, Button, Field, TextInput } from "@/components/dashboard/ui";
import { ApiError, authApi } from "@/lib/api";

export default function ForgotPasswordPage() {
  const [email, setEmail] = useState("");
  const [sent, setSent] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const result = await authApi.requestReset(email.trim());
      setSent(result.message);
    } catch (err) {
      setError(err instanceof ApiError && err.status === 422 ? "Enter a valid email address." : "Something went wrong. Please try again.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <AuthCard title="Reset your password">
      {sent ? (
        <div className="space-y-4">
          <Alert kind="success">{sent}</Alert>
          <p className="text-sm text-gray-600">The link works once and expires in 30 minutes.</p>
          <Link href="/dashboard/login" className="text-sm text-brand-700 hover:underline">
            Back to sign in
          </Link>
        </div>
      ) : (
        <form onSubmit={onSubmit} className="space-y-4" noValidate>
          {error ? <Alert>{error}</Alert> : null}
          <Field label="Email" htmlFor="email" hint="We'll email you a link to choose a new password.">
            <TextInput id="email" type="email" autoComplete="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
          </Field>
          <Button type="submit" className="w-full" disabled={busy || !email}>
            {busy ? "Sending…" : "Send reset link"}
          </Button>
          <p className="text-center text-sm">
            <Link href="/dashboard/login" className="text-brand-700 hover:underline">
              Back to sign in
            </Link>
          </p>
        </form>
      )}
    </AuthCard>
  );
}
