"use client";

import { useState, type FormEvent } from "react";

import { useAuth } from "@/components/dashboard/AuthProvider";
import { Alert, Button, Field, TextInput } from "@/components/dashboard/ui";
import { ApiError, authApi } from "@/lib/api";

const MIN_LENGTH = 10;

export default function AccountPage() {
  const { me, refresh } = useAuth();
  const [name, setName] = useState(me.name);
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [repeat, setRepeat] = useState("");
  const [message, setMessage] = useState<{ kind: "error" | "success"; text: string } | null>(null);
  const [busy, setBusy] = useState(false);

  async function save(body: Parameters<typeof authApi.updateMe>[0], done: string) {
    setBusy(true);
    setMessage(null);
    try {
      await authApi.updateMe(body);
      await refresh();
      setMessage({ kind: "success", text: done });
      return true;
    } catch (err) {
      setMessage({ kind: "error", text: err instanceof ApiError ? err.message : "That didn't work. Please try again." });
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function onName(event: FormEvent) {
    event.preventDefault();
    await save({ name: name.trim() }, "Name updated.");
  }

  async function onPassword(event: FormEvent) {
    event.preventDefault();
    if (next.length < MIN_LENGTH) return setMessage({ kind: "error", text: `Use at least ${MIN_LENGTH} characters.` });
    if (next !== repeat) return setMessage({ kind: "error", text: "The new passwords don't match." });
    const ok = await save(
      { current_password: current, new_password: next },
      "Password changed. Your other sessions have been signed out."
    );
    if (ok) {
      setCurrent("");
      setNext("");
      setRepeat("");
    }
  }

  return (
    <section className="max-w-lg space-y-6">
      <h1 className="text-2xl font-semibold text-gray-900">Account</h1>
      {message ? <Alert kind={message.kind}>{message.text}</Alert> : null}

      <form onSubmit={onName} className="space-y-3 rounded-lg border border-gray-200 bg-white p-4">
        <p className="text-sm text-gray-600">
          Signed in as <span className="font-medium text-gray-900">{me.email}</span> ({me.role})
        </p>
        <Field label="Display name" htmlFor="name">
          <TextInput id="name" value={name} maxLength={200} onChange={(e) => setName(e.target.value)} />
        </Field>
        <Button type="submit" disabled={busy || !name.trim() || name.trim() === me.name}>
          Save name
        </Button>
      </form>

      <form onSubmit={onPassword} className="space-y-3 rounded-lg border border-gray-200 bg-white p-4">
        <h2 className="font-medium text-gray-900">Change password</h2>
        <Field label="Current password" htmlFor="current">
          <TextInput id="current" type="password" autoComplete="current-password" value={current} onChange={(e) => setCurrent(e.target.value)} />
        </Field>
        <Field label="New password" htmlFor="new" hint={`At least ${MIN_LENGTH} characters.`}>
          <TextInput id="new" type="password" autoComplete="new-password" value={next} onChange={(e) => setNext(e.target.value)} />
        </Field>
        <Field label="Repeat new password" htmlFor="repeat">
          <TextInput id="repeat" type="password" autoComplete="new-password" value={repeat} onChange={(e) => setRepeat(e.target.value)} />
        </Field>
        <Button type="submit" disabled={busy || !current || !next || !repeat}>
          Change password
        </Button>
      </form>
    </section>
  );
}
