"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";

import { useAuth } from "@/components/dashboard/AuthProvider";
import { formatDateTime } from "@/components/dashboard/format";
import { Alert, Button, Field, Spinner, TextInput } from "@/components/dashboard/ui";
import { ApiError, usersApi, type StaffRole, type StaffUser } from "@/lib/api";

/** Team management (admin). Agents see a notice; the API returns 403 anyway. */
export default function TeamPage() {
  const { me, isAdmin } = useAuth();
  const [users, setUsers] = useState<StaffUser[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const [role, setRole] = useState<StaffRole>("agent");

  const load = useCallback(async () => {
    try {
      setUsers(await usersApi.list());
      setError(null);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Couldn't load the team.");
    }
  }, []);

  useEffect(() => {
    if (isAdmin) void load();
  }, [isAdmin, load]);

  if (!isAdmin) {
    return <Alert kind="info">Only admins can manage the team.</Alert>;
  }

  async function run(action: () => Promise<unknown>, done: string) {
    setBusy(true);
    setNotice(null);
    setError(null);
    try {
      await action();
      await load();
      setNotice(done);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "That didn't work. Please try again.");
    } finally {
      setBusy(false);
    }
  }

  async function onInvite(event: FormEvent) {
    event.preventDefault();
    const address = email.trim();
    await run(() => usersApi.invite({ email: address, name: name.trim(), role }), `Invitation sent to ${address}.`);
    setEmail("");
    setName("");
    setRole("agent");
  }

  return (
    <section className="space-y-6">
      <h1 className="text-2xl font-semibold text-gray-900">Team</h1>
      {error ? <Alert>{error}</Alert> : null}
      {notice ? <Alert kind="success">{notice}</Alert> : null}

      <form onSubmit={onInvite} className="grid gap-3 rounded-lg border border-gray-200 bg-white p-4 sm:grid-cols-4 sm:items-end">
        <Field label="Email" htmlFor="invite-email">
          <TextInput id="invite-email" type="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
        </Field>
        <Field label="Name" htmlFor="invite-name">
          <TextInput id="invite-name" value={name} onChange={(e) => setName(e.target.value)} />
        </Field>
        <Field label="Role" htmlFor="invite-role">
          <select
            id="invite-role"
            value={role}
            onChange={(e) => setRole(e.target.value as StaffRole)}
            className="block w-full rounded-md border border-gray-300 bg-white px-2 py-2 text-sm"
          >
            <option value="agent">Agent</option>
            <option value="admin">Admin</option>
          </select>
        </Field>
        <Button type="submit" disabled={busy || !email.trim()}>
          Send invite
        </Button>
        <p className="text-xs text-gray-500 sm:col-span-4">The invite email contains a link (valid 72 hours) to set a password.</p>
      </form>

      {users === null ? (
        <Spinner label="Loading team…" />
      ) : (
        <ul className="divide-y divide-gray-100 rounded-lg border border-gray-200 bg-white">
          {users.map((u) => {
            const self = u.id === me.id;
            return (
              <li key={u.id} className="flex flex-wrap items-center justify-between gap-3 p-4">
                <div className="min-w-0">
                  <p className="truncate font-medium text-gray-900">
                    {u.name || u.email} {self ? <span className="text-xs text-gray-500">(you)</span> : null}
                  </p>
                  <p className="truncate text-sm text-gray-500">{u.email}</p>
                  <p className="text-xs text-gray-400">Last sign-in: {formatDateTime(u.last_login_at)}</p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <label className="sr-only" htmlFor={`role-${u.id}`}>
                    Role for {u.email}
                  </label>
                  <select
                    id={`role-${u.id}`}
                    value={u.role}
                    disabled={busy}
                    onChange={(e) =>
                      void run(() => usersApi.update(u.id, { role: e.target.value as StaffRole }), `Role updated for ${u.email}.`)
                    }
                    className="rounded-md border border-gray-300 bg-white px-2 py-1.5 text-sm"
                  >
                    <option value="agent">Agent</option>
                    <option value="admin">Admin</option>
                  </select>
                  <span className={`rounded-full px-2 py-0.5 text-xs ${u.is_active ? "bg-green-50 text-green-800" : "bg-gray-100 text-gray-600"}`}>
                    {u.is_active ? "Active" : "Deactivated"}
                  </span>
                  <Button
                    variant={u.is_active ? "secondary" : "primary"}
                    disabled={busy}
                    onClick={() => {
                      const action = u.is_active ? "Deactivate" : "Reactivate";
                      if (!u.is_active || window.confirm(`${action} ${u.email}? They will be signed out immediately.`)) {
                        void run(() => usersApi.update(u.id, { is_active: !u.is_active }), `${action}d ${u.email}.`);
                      }
                    }}
                  >
                    {u.is_active ? "Deactivate" : "Reactivate"}
                  </Button>
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
