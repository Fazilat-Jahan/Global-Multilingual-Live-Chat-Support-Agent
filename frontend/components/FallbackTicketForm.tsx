"use client";

import { useState, type FormEvent } from "react";
import { browserTicketLanguage, submitFallbackTicket } from "@/lib/widgetApi";
import EscalationCard from "./EscalationCard";

const MAX_ISSUE_CHARS = 2000;

interface FallbackTicketFormProps {
  wsUrl: string;
}

/**
 * Spec 6.1.1 / 20.3: when the AI is unavailable, the customer can still
 * leave their email and issue; the backend creates a ticket without an LLM.
 */
export default function FallbackTicketForm({ wsUrl }: FallbackTicketFormProps) {
  const [email, setEmail] = useState("");
  const [issue, setIssue] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [ticket, setTicket] = useState<{ number: string; email: string } | null>(null);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submitting) return;
    setSubmitting(true);
    setError(null);
    const result = await submitFallbackTicket(wsUrl, email.trim(), issue.trim(), browserTicketLanguage());
    setSubmitting(false);
    if (result.ok) {
      setTicket({ number: result.ticketNumber, email: email.trim() });
    } else if (result.ticketNumber) {
      setTicket({ number: result.ticketNumber, email: "" });
    } else {
      setError(result.message);
    }
  }

  if (ticket) {
    return <EscalationCard ticketNumber={ticket.number} email={ticket.email || null} />;
  }

  return (
    <form
      onSubmit={handleSubmit}
      className="mt-1 max-w-[85%] space-y-2 rounded-xl border border-slate-200 bg-white p-3 text-sm"
      aria-label="Contact support by email"
    >
      <p className="text-xs text-slate-600">Leave your email and we&apos;ll get back to you.</p>
      <label className="block text-xs font-medium text-slate-700">
        Email
        <input
          type="email"
          required
          maxLength={254}
          dir="ltr"
          autoComplete="email"
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          className="mt-1 w-full rounded-lg border border-slate-300 px-2 py-1.5 text-sm focus:outline-none focus:ring-2 focus:ring-brand-500"
        />
      </label>
      <label className="block text-xs font-medium text-slate-700">
        How can we help?
        <textarea
          required
          maxLength={MAX_ISSUE_CHARS}
          rows={3}
          dir="auto"
          value={issue}
          onChange={(e) => setIssue(e.target.value)}
          className="mt-1 w-full resize-none rounded-lg border border-slate-300 px-2 py-1.5 text-sm focus:outline-none focus:ring-2 focus:ring-brand-500"
        />
      </label>
      {error && (
        <p role="alert" className="text-xs text-red-700">
          {error}
        </p>
      )}
      <button
        type="submit"
        disabled={submitting}
        className="w-full rounded-lg bg-brand-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-brand-700 disabled:opacity-60"
      >
        {submitting ? "Sending…" : "Send to support"}
      </button>
    </form>
  );
}
