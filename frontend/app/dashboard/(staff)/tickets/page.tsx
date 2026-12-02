"use client";

import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useMemo, useState, type FormEvent } from "react";

import { DeliveryBadge, formatDateTime, PriorityBadge, StatusBadge, statusLabel } from "@/components/dashboard/format";
import { Alert, Button, Spinner, TextInput } from "@/components/dashboard/ui";
import { usePolling } from "@/components/dashboard/usePolling";
import {
  ApiError,
  TICKET_PRIORITIES,
  TICKET_STATUSES,
  ticketsApi,
  type Page,
  type TicketListQuery,
  type TicketSummary,
} from "@/lib/api";

const PAGE_SIZE = 25;
const SORTS: { value: string; label: string }[] = [
  { value: "-created_at", label: "Newest first" },
  { value: "created_at", label: "Oldest first" },
  { value: "-updated_at", label: "Recently updated" },
  { value: "-priority", label: "Highest priority" },
];
const FILTER_KEYS = ["status", "priority", "assignee", "q", "from", "to", "sort", "page"] as const;

function selectClass(): string {
  return "rounded-md border border-gray-300 bg-white px-2 py-2 text-sm focus:border-brand-500 focus:outline-none focus:ring-1 focus:ring-brand-500";
}

function TicketsView() {
  const router = useRouter();
  const pathname = usePathname() ?? "/dashboard/tickets";
  const params = useSearchParams();

  const query: TicketListQuery = useMemo(() => {
    const get = (key: string) => params?.get(key) ?? "";
    return {
      status: get("status") as TicketListQuery["status"],
      priority: get("priority") as TicketListQuery["priority"],
      assignee: get("assignee"),
      q: get("q"),
      from: get("from"),
      to: get("to"),
      sort: get("sort") || "-created_at",
      page: Math.max(1, Number(get("page")) || 1),
      page_size: PAGE_SIZE,
    };
  }, [params]);

  const [data, setData] = useState<Page<TicketSummary> | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [search, setSearch] = useState(query.q ?? "");

  useEffect(() => setSearch(query.q ?? ""), [query.q]);

  const load = useCallback(
    async (showSpinner: boolean) => {
      if (showSpinner) setLoading(true);
      try {
        setData(await ticketsApi.list(query));
        setError(null);
      } catch (err) {
        setError(err instanceof ApiError ? err.message : "Couldn't load tickets.");
      } finally {
        setLoading(false);
      }
    },
    [query]
  );

  useEffect(() => {
    void load(true);
  }, [load]);
  usePolling(() => void load(false));

  function update(changes: Partial<Record<(typeof FILTER_KEYS)[number], string>>) {
    const next = new URLSearchParams(params?.toString() ?? "");
    for (const [key, value] of Object.entries(changes)) {
      if (value) next.set(key, value);
      else next.delete(key);
    }
    if (!("page" in changes)) next.delete("page"); // a new filter starts at page 1
    const text = next.toString();
    router.replace(text ? `${pathname}?${text}` : pathname);
  }

  function onSearch(event: FormEvent) {
    event.preventDefault();
    update({ q: search.trim() });
  }

  const totalPages = data ? Math.max(1, Math.ceil(data.total / PAGE_SIZE)) : 1;
  const hasFilters = FILTER_KEYS.some((key) => key !== "sort" && key !== "page" && params?.get(key));

  return (
    <section className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h1 className="text-2xl font-semibold text-gray-900">Tickets</h1>
        {data ? <p className="text-sm text-gray-500">{data.total} total · refreshes every 20 s</p> : null}
      </div>

      <div className="space-y-3 rounded-lg border border-gray-200 bg-white p-3">
        <form onSubmit={onSearch} className="flex gap-2" role="search">
          <label htmlFor="ticket-search" className="sr-only">
            Search tickets
          </label>
          <TextInput
            id="ticket-search"
            placeholder="Search number (T-000142), email, name or text"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
          <Button type="submit" variant="secondary">
            Search
          </Button>
        </form>
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-6">
          <label className="sr-only" htmlFor="f-status">Status</label>
          <select id="f-status" className={selectClass()} value={query.status ?? ""} onChange={(e) => update({ status: e.target.value })}>
            <option value="">All statuses</option>
            {TICKET_STATUSES.map((s) => (
              <option key={s} value={s}>
                {statusLabel(s)}
              </option>
            ))}
          </select>
          <label className="sr-only" htmlFor="f-priority">Priority</label>
          <select id="f-priority" className={selectClass()} value={query.priority ?? ""} onChange={(e) => update({ priority: e.target.value })}>
            <option value="">All priorities</option>
            {TICKET_PRIORITIES.map((p) => (
              <option key={p} value={p}>
                {p}
              </option>
            ))}
          </select>
          <label className="sr-only" htmlFor="f-assignee">Assignee</label>
          <select id="f-assignee" className={selectClass()} value={query.assignee ?? ""} onChange={(e) => update({ assignee: e.target.value })}>
            <option value="">Anyone</option>
            <option value="me">Assigned to me</option>
            <option value="unassigned">Unassigned</option>
          </select>
          <label className="sr-only" htmlFor="f-from">From date</label>
          <input id="f-from" type="date" className={selectClass()} value={query.from ?? ""} onChange={(e) => update({ from: e.target.value })} />
          <label className="sr-only" htmlFor="f-to">To date</label>
          <input id="f-to" type="date" className={selectClass()} value={query.to ?? ""} onChange={(e) => update({ to: e.target.value })} />
          <label className="sr-only" htmlFor="f-sort">Sort</label>
          <select id="f-sort" className={selectClass()} value={query.sort} onChange={(e) => update({ sort: e.target.value })}>
            {SORTS.map((s) => (
              <option key={s.value} value={s.value}>
                {s.label}
              </option>
            ))}
          </select>
        </div>
        {hasFilters ? (
          <button type="button" className="text-sm text-brand-700 hover:underline" onClick={() => router.replace(pathname)}>
            Clear filters
          </button>
        ) : null}
      </div>

      {error ? (
        <Alert>
          {error}{" "}
          <button type="button" className="underline" onClick={() => void load(true)}>
            Retry
          </button>
        </Alert>
      ) : null}

      {loading && !data ? (
        <Spinner label="Loading tickets…" />
      ) : data && data.items.length === 0 ? (
        <div className="rounded-lg border border-dashed border-gray-300 bg-white p-8 text-center text-sm text-gray-600">
          {hasFilters ? "No tickets match these filters." : "No tickets yet. Escalations from the chat will appear here."}
        </div>
      ) : data ? (
        <>
          {/* Desktop table */}
          <div className="hidden overflow-x-auto rounded-lg border border-gray-200 bg-white md:block">
            <table className="min-w-full divide-y divide-gray-200 text-sm">
              <thead className="bg-gray-50 text-left text-xs font-semibold uppercase tracking-wide text-gray-500">
                <tr>
                  <th scope="col" className="px-3 py-2">Ticket</th>
                  <th scope="col" className="px-3 py-2">Customer</th>
                  <th scope="col" className="px-3 py-2">Summary</th>
                  <th scope="col" className="px-3 py-2">Status</th>
                  <th scope="col" className="px-3 py-2">Priority</th>
                  <th scope="col" className="px-3 py-2">Assignee</th>
                  <th scope="col" className="px-3 py-2">Email</th>
                  <th scope="col" className="px-3 py-2">Created</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-gray-100">
                {data.items.map((t) => (
                  <tr key={t.id} className="hover:bg-gray-50">
                    <td className="whitespace-nowrap px-3 py-2 font-medium">
                      <Link href={`/dashboard/tickets/${t.id}`} className="text-brand-700 hover:underline">
                        {t.number}
                      </Link>
                    </td>
                    <td className="max-w-[12rem] truncate px-3 py-2" title={t.customer_email ?? ""}>
                      {t.customer_name || t.customer_email || "—"}
                      <span className="ml-1 text-xs text-gray-400">{t.customer_language}</span>
                    </td>
                    <td className="max-w-xs truncate px-3 py-2 text-gray-700" title={t.summary}>
                      {t.summary}
                    </td>
                    <td className="px-3 py-2"><StatusBadge status={t.status} /></td>
                    <td className="px-3 py-2"><PriorityBadge priority={t.priority} /></td>
                    <td className="whitespace-nowrap px-3 py-2 text-gray-700">{t.assignee_name ?? "—"}</td>
                    <td className="px-3 py-2"><DeliveryBadge status={t.customer_email_status} /></td>
                    <td className="whitespace-nowrap px-3 py-2 text-gray-500">{formatDateTime(t.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {/* Mobile cards */}
          <ul className="space-y-2 md:hidden">
            {data.items.map((t) => (
              <li key={t.id}>
                <Link href={`/dashboard/tickets/${t.id}`} className="block rounded-lg border border-gray-200 bg-white p-3 hover:bg-gray-50">
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-medium text-brand-700">{t.number}</span>
                    <StatusBadge status={t.status} />
                  </div>
                  <p className="mt-1 line-clamp-2 text-sm text-gray-800">{t.summary}</p>
                  <div className="mt-2 flex flex-wrap items-center gap-2 text-xs text-gray-500">
                    <PriorityBadge priority={t.priority} />
                    <span>{t.customer_name || t.customer_email || "—"}</span>
                    <span>· {formatDateTime(t.created_at)}</span>
                  </div>
                </Link>
              </li>
            ))}
          </ul>

          <nav className="flex items-center justify-between text-sm" aria-label="Pagination">
            <Button variant="secondary" disabled={(query.page ?? 1) <= 1} onClick={() => update({ page: String((query.page ?? 1) - 1) })}>
              Previous
            </Button>
            <span className="text-gray-600">
              Page {query.page} of {totalPages}
            </span>
            <Button variant="secondary" disabled={(query.page ?? 1) >= totalPages} onClick={() => update({ page: String((query.page ?? 1) + 1) })}>
              Next
            </Button>
          </nav>
        </>
      ) : null}
    </section>
  );
}

export default function TicketsPage() {
  return (
    <Suspense fallback={<Spinner label="Loading tickets…" />}>
      <TicketsView />
    </Suspense>
  );
}
