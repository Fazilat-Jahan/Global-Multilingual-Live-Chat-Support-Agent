"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState, type FormEvent, type ReactNode } from "react";

import { useAuth } from "@/components/dashboard/AuthProvider";
import { DeliveryBadge, formatDateTime, PriorityBadge, StatusBadge, statusLabel } from "@/components/dashboard/format";
import { Transcript } from "@/components/dashboard/Transcript";
import { Alert, Button, Spinner } from "@/components/dashboard/ui";
import {
  ApiError,
  TICKET_PRIORITIES,
  TICKET_STATUSES,
  ticketsApi,
  usersApi,
  type StaffUser,
  type TicketDetail,
  type TicketEvent,
  type TicketPriority,
  type TicketStatus,
} from "@/lib/api";

const EVENT_LABELS: Record<string, string> = {
  created: "Ticket created",
  status_changed: "Status changed",
  assigned: "Assignee changed",
  priority_changed: "Priority changed",
  note_added: "Note added",
  email_sent: "Confirmation email sent",
  email_failed: "Confirmation email failed",
  customer_data_deleted: "Customer data deleted",
};

function eventDetail(event: TicketEvent, names: Map<string, string>): string {
  if (event.event_type === "assigned") {
    const name = (id: string | null) => (id ? names.get(id) ?? "a staff member" : "nobody");
    return `${name(event.old_value)} → ${name(event.new_value)}`;
  }
  if (event.event_type === "status_changed" || event.event_type === "priority_changed") {
    return `${(event.old_value ?? "—").replace("_", " ").toLowerCase()} → ${(event.new_value ?? "—").replace("_", " ").toLowerCase()}`;
  }
  return event.new_value && event.event_type === "customer_data_deleted" ? event.new_value : "";
}

function selectClass(): string {
  return "w-full rounded-md border border-gray-300 bg-white px-2 py-2 text-sm focus:border-brand-500 focus:outline-none focus:ring-1 focus:ring-brand-500";
}

function Card({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="rounded-lg border border-gray-200 bg-white p-4">
      <h2 className="mb-3 text-sm font-semibold uppercase tracking-wide text-gray-500">{title}</h2>
      {children}
    </section>
  );
}

export default function TicketDetailPage() {
  const params = useParams<{ id: string }>();
  const id = params?.id ?? "";
  const { me, isAdmin } = useAuth();

  const [ticket, setTicket] = useState<TicketDetail | null>(null);
  const [staff, setStaff] = useState<StaffUser[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState("");

  const load = useCallback(async () => {
    try {
      setTicket(await ticketsApi.get(id));
      setError(null);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Couldn't load this ticket.");
    }
  }, [id]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    if (!isAdmin) return; // only admins may list the team; agents can assign to themselves
    usersApi
      .list()
      .then((users) => setStaff(users.filter((u) => u.is_active)))
      .catch(() => setStaff([]));
  }, [isAdmin]);

  async function act(action: () => Promise<unknown>, done?: string) {
    setBusy(true);
    setNotice(null);
    try {
      await action();
      await load();
      if (done) setNotice(done);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "That didn't work. Please try again.");
    } finally {
      setBusy(false);
    }
  }

  if (error && !ticket) {
    return (
      <div className="space-y-3">
        <Alert>{error}</Alert>
        <Link href="/dashboard/tickets" className="text-sm text-brand-700 hover:underline">
          ← Back to tickets
        </Link>
      </div>
    );
  }
  if (!ticket) return <Spinner label="Loading ticket…" />;

  const names = new Map<string, string>(staff.map((u) => [u.id, u.name || u.email]));
  names.set(me.id, me.name || me.email);
  if (ticket.assigned_to && ticket.assignee_name) names.set(ticket.assigned_to, ticket.assignee_name);
  const assigneeOptions: { id: string; label: string }[] = isAdmin
    ? staff.map((u) => ({ id: u.id, label: u.name || u.email }))
    : [{ id: me.id, label: `Me (${me.name || me.email})` }];
  if (ticket.assigned_to && !assigneeOptions.some((o) => o.id === ticket.assigned_to)) {
    assigneeOptions.push({ id: ticket.assigned_to, label: ticket.assignee_name ?? "Current assignee" });
  }

  const subject = encodeURIComponent(`Re: [${ticket.number}] ${ticket.summary}`.slice(0, 180));
  const mailto = ticket.customer_email ? `mailto:${ticket.customer_email}?subject=${subject}` : null;

  async function onAddNote(event: FormEvent) {
    event.preventDefault();
    const text = note.trim();
    if (!text) return;
    await act(() => ticketsApi.addNote(id, text), "Note added.");
    setNote("");
  }

  return (
    <div className="space-y-4">
      <Link href="/dashboard/tickets" className="text-sm text-brand-700 hover:underline">
        ← Back to tickets
      </Link>

      <header className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold text-gray-900">{ticket.number}</h1>
          <p className="mt-1 text-sm text-gray-500">
            Created {formatDateTime(ticket.created_at)}
            {ticket.resolved_at ? ` · resolved ${formatDateTime(ticket.resolved_at)}` : ""}
          </p>
        </div>
        <div className="flex gap-2">
          <StatusBadge status={ticket.status} />
          <PriorityBadge priority={ticket.priority} />
        </div>
      </header>

      {error ? <Alert>{error}</Alert> : null}
      {notice ? <Alert kind="success">{notice}</Alert> : null}

      <section aria-label="Ticket controls" className="grid gap-3 rounded-lg border border-gray-200 bg-white p-4 sm:grid-cols-3">
        <label className="space-y-1 text-sm">
          <span className="font-medium text-gray-700">Status</span>
          <select
            className={selectClass()}
            value={ticket.status}
            disabled={busy}
            onChange={(e) => void act(() => ticketsApi.update(id, { status: e.target.value as TicketStatus }))}
          >
            {TICKET_STATUSES.map((s) => (
              <option key={s} value={s}>
                {statusLabel(s)}
              </option>
            ))}
          </select>
        </label>
        <label className="space-y-1 text-sm">
          <span className="font-medium text-gray-700">Priority</span>
          <select
            className={selectClass()}
            value={ticket.priority}
            disabled={busy}
            onChange={(e) => void act(() => ticketsApi.update(id, { priority: e.target.value as TicketPriority }))}
          >
            {TICKET_PRIORITIES.map((p) => (
              <option key={p} value={p}>
                {p}
              </option>
            ))}
          </select>
        </label>
        <label className="space-y-1 text-sm">
          <span className="font-medium text-gray-700">Assignee</span>
          <select
            className={selectClass()}
            value={ticket.assigned_to ?? ""}
            disabled={busy}
            onChange={(e) => void act(() => ticketsApi.update(id, { assigned_to: e.target.value || null }))}
          >
            <option value="">Unassigned</option>
            {assigneeOptions.map((o) => (
              <option key={o.id} value={o.id}>
                {o.label}
              </option>
            ))}
          </select>
        </label>
      </section>

      <div className="grid gap-4 lg:grid-cols-3">
        <div className="space-y-4 lg:col-span-2">
          <Card title="Summary for staff">
            <p className="whitespace-pre-wrap text-sm text-gray-800">{ticket.summary}</p>
          </Card>
          <Card title="Customer's own words">
            {ticket.issue_description ? (
              <p dir="auto" className="whitespace-pre-wrap text-sm text-gray-800">
                {ticket.issue_description}
              </p>
            ) : (
              <p className="text-sm italic text-gray-500">Not available (deleted or not provided).</p>
            )}
          </Card>
          <Card title="Transcript">
            <Transcript messages={ticket.transcript} />
          </Card>
          <Card title="Internal notes">
            <p className="mb-3 text-xs text-gray-500">Only staff see notes. They are never sent to the customer.</p>
            {ticket.notes.length === 0 ? <p className="mb-3 text-sm text-gray-500">No notes yet.</p> : null}
            <ul className="mb-3 space-y-2">
              {ticket.notes.map((n) => (
                <li key={n.id} className="rounded-md bg-yellow-50 p-2 text-sm">
                  <p dir="auto" className="whitespace-pre-wrap text-gray-800">
                    {n.body}
                  </p>
                  <p className="mt-1 text-xs text-gray-500">
                    {n.author_name ?? "Former staff member"} · {formatDateTime(n.created_at)}
                  </p>
                </li>
              ))}
            </ul>
            <form onSubmit={onAddNote} className="space-y-2">
              <label htmlFor="note" className="sr-only">
                Add a note
              </label>
              <textarea
                id="note"
                rows={3}
                maxLength={5000}
                value={note}
                onChange={(e) => setNote(e.target.value)}
                placeholder="Add an internal note…"
                className="block w-full rounded-md border border-gray-300 px-3 py-2 text-sm focus:border-brand-500 focus:outline-none focus:ring-1 focus:ring-brand-500"
              />
              <Button type="submit" disabled={busy || !note.trim()}>
                Add note
              </Button>
            </form>
          </Card>
        </div>

        <div className="space-y-4">
          <Card title="Customer">
            <dl className="space-y-2 text-sm">
              <div>
                <dt className="text-gray-500">Name</dt>
                <dd className="text-gray-900">{ticket.customer_name || "—"}</dd>
              </div>
              <div>
                <dt className="text-gray-500">Email</dt>
                <dd className="break-all text-gray-900">{ticket.customer_email || "— (deleted)"}</dd>
              </div>
              <div>
                <dt className="text-gray-500">Language</dt>
                <dd className="text-gray-900">{ticket.customer_language}</dd>
              </div>
            </dl>
            {ticket.customer_email ? (
              <div className="mt-3 flex flex-wrap gap-2">
                <Button
                  variant="secondary"
                  onClick={() =>
                    void navigator.clipboard
                      .writeText(ticket.customer_email ?? "")
                      .then(() => setNotice("Email copied."))
                      .catch(() => setError("Couldn't copy. Select the address instead."))
                  }
                >
                  Copy email
                </Button>
                {mailto ? (
                  <a
                    href={mailto}
                    className="inline-flex items-center rounded-md bg-brand-600 px-3 py-2 text-sm font-medium text-white hover:bg-brand-700"
                  >
                    Reply by email
                  </a>
                ) : null}
              </div>
            ) : null}
          </Card>

          <Card title="Emails">
            <dl className="space-y-2 text-sm">
              <div className="flex items-center justify-between">
                <dt className="text-gray-600">Customer confirmation</dt>
                <dd>
                  <DeliveryBadge status={ticket.customer_email_status} />
                </dd>
              </div>
              <div className="flex items-center justify-between">
                <dt className="text-gray-600">Team notification</dt>
                <dd>
                  <DeliveryBadge status={ticket.team_notification_status} />
                </dd>
              </div>
            </dl>
            <Button
              variant="secondary"
              className="mt-3"
              disabled={busy || !ticket.customer_email}
              onClick={() =>
                void act(() => ticketsApi.resendConfirmation(id), "Confirmation queued. The status updates when it is sent.")
              }
            >
              Resend confirmation
            </Button>
          </Card>

          <Card title="Activity">
            {ticket.events.length === 0 ? (
              <p className="text-sm text-gray-500">No activity yet.</p>
            ) : (
              <ol className="space-y-2 text-sm">
                {ticket.events.map((e) => (
                  <li key={e.id} className="border-l-2 border-gray-200 pl-3">
                    <p className="text-gray-900">
                      {EVENT_LABELS[e.event_type] ?? e.event_type}
                      {eventDetail(e, names) ? <span className="text-gray-600">: {eventDetail(e, names)}</span> : null}
                    </p>
                    <p className="text-xs text-gray-500">
                      {e.actor_id ? e.actor_name ?? "Former staff member" : "System"} · {formatDateTime(e.created_at)}
                    </p>
                  </li>
                ))}
              </ol>
            )}
          </Card>

          {isAdmin ? (
            <Card title="Danger zone">
              <p className="mb-3 text-sm text-gray-600">
                Erase the customer&apos;s email, name, own words and the chat transcript. The staff summary and the activity log stay.
              </p>
              <Button
                variant="danger"
                disabled={busy || !ticket.customer_email}
                onClick={() => {
                  if (window.confirm(`Delete this customer's personal data from ${ticket.number}? This can't be undone.`)) {
                    void act(() => ticketsApi.deleteCustomerData(id), "Customer data deleted.");
                  }
                }}
              >
                Delete customer data
              </Button>
            </Card>
          ) : null}
        </div>
      </div>
    </div>
  );
}
