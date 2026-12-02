"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { useAuth } from "@/components/dashboard/AuthProvider";
import { formatDateTime } from "@/components/dashboard/format";
import { Alert, Spinner } from "@/components/dashboard/ui";
import { usePolling } from "@/components/dashboard/usePolling";
import { ApiError, llmApi, ticketsApi, type ProviderStatus, type TicketListQuery } from "@/lib/api";

interface Count {
  label: string;
  href: string;
  query: TicketListQuery;
}

const COUNTS: Count[] = [
  { label: "Open", href: "/dashboard/tickets?status=OPEN", query: { status: "OPEN" } },
  { label: "Assigned to me", href: "/dashboard/tickets?assignee=me", query: { assignee: "me" } },
  { label: "Unassigned", href: "/dashboard/tickets?assignee=unassigned", query: { assignee: "unassigned" } },
  { label: "Urgent", href: "/dashboard/tickets?priority=urgent", query: { priority: "urgent" } },
];

const STATE_STYLE: Record<ProviderStatus["state"], string> = {
  ok: "bg-green-500",
  cooling: "bg-amber-500",
  open: "bg-red-500",
};

/** Overview: ticket counts and the AI model status strip (spec 18.1). */
export default function OverviewPage() {
  const { me } = useAuth();
  const [counts, setCounts] = useState<(number | null)[]>(COUNTS.map(() => null));
  const [providers, setProviders] = useState<ProviderStatus[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const totals = await Promise.all(COUNTS.map((c) => ticketsApi.list({ ...c.query, page_size: 1 })));
      setCounts(totals.map((t) => t.total));
      setProviders((await llmApi.status()).providers);
      setError(null);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Couldn't load the overview.");
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);
  usePolling(() => void load());

  return (
    <section className="space-y-6">
      <h1 className="text-2xl font-semibold text-gray-900">Welcome, {me.name || me.email}</h1>
      {error ? <Alert>{error}</Alert> : null}

      <ul className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        {COUNTS.map((c, i) => (
          <li key={c.label}>
            <Link href={c.href} className="block rounded-lg border border-gray-200 bg-white p-4 hover:bg-gray-50">
              <p className="text-sm text-gray-500">{c.label}</p>
              <p className="mt-1 text-3xl font-semibold text-gray-900">{counts[i] ?? "…"}</p>
            </Link>
          </li>
        ))}
      </ul>

      <section aria-labelledby="ai-status" className="rounded-lg border border-gray-200 bg-white p-4">
        <h2 id="ai-status" className="mb-3 text-sm font-semibold uppercase tracking-wide text-gray-500">
          AI model status
        </h2>
        {providers === null ? (
          <Spinner label="Checking providers…" />
        ) : providers.length === 0 ? (
          <p className="text-sm text-gray-600">No AI provider is configured.</p>
        ) : (
          <ul className="flex flex-wrap gap-3">
            {providers.map((p) => (
              <li key={p.position} className="flex min-w-[14rem] flex-1 items-start gap-2 rounded-md border border-gray-100 p-3 text-sm">
                <span className={`mt-1.5 h-2.5 w-2.5 shrink-0 rounded-full ${STATE_STYLE[p.state]}`} aria-hidden="true" />
                <div>
                  <p className="font-medium text-gray-900">
                    {p.position}. {p.name} <span className="text-xs font-normal text-gray-500">({p.tier})</span>
                  </p>
                  <p className="text-xs text-gray-500">{p.model}</p>
                  <p className="text-xs text-gray-600">
                    <span className="sr-only">State: </span>
                    {p.state === "ok" ? "Working" : p.state === "cooling" ? "Cooling down" : "Unavailable"}
                    {p.available_again_at && p.state !== "ok" ? ` until ${formatDateTime(p.available_again_at)}` : ""}
                    {` · ${p.requests_today} requests today`}
                  </p>
                </div>
              </li>
            ))}
          </ul>
        )}
      </section>
    </section>
  );
}
