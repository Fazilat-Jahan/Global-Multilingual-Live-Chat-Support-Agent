"use client";

import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { Suspense, useCallback, useEffect, useMemo, useState } from "react";

import { formatDateTime } from "@/components/dashboard/format";
import { Alert, Button, Spinner } from "@/components/dashboard/ui";
import { usePolling } from "@/components/dashboard/usePolling";
import { ApiError, conversationsApi, type ConversationListQuery, type ConversationSummary, type Page } from "@/lib/api";

const PAGE_SIZE = 25;

function selectClass(): string {
  return "rounded-md border border-gray-300 bg-white px-2 py-2 text-sm focus:border-brand-500 focus:outline-none focus:ring-1 focus:ring-brand-500";
}

function thumbs(value: number | null): string {
  return value === null ? "n/a" : String(value);
}

function ConversationsView() {
  const router = useRouter();
  const pathname = usePathname() ?? "/dashboard/conversations";
  const params = useSearchParams();
  const query: ConversationListQuery = useMemo(() => {
    const get = (key: string) => params?.get(key) ?? "";
    return {
      escalated: get("escalated") as ConversationListQuery["escalated"],
      language: get("language"),
      from: get("from"),
      to: get("to"),
      page: Math.max(1, Number(get("page")) || 1),
      page_size: PAGE_SIZE,
    };
  }, [params]);

  const [data, setData] = useState<Page<ConversationSummary> | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setData(await conversationsApi.list(query));
      setError(null);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Couldn't load conversations.");
    }
  }, [query]);

  useEffect(() => {
    void load();
  }, [load]);
  usePolling(() => void load());

  function update(changes: Record<string, string>) {
    const next = new URLSearchParams(params?.toString() ?? "");
    for (const [key, value] of Object.entries(changes)) {
      if (value) next.set(key, value);
      else next.delete(key);
    }
    if (!("page" in changes)) next.delete("page");
    const text = next.toString();
    router.replace(text ? `${pathname}?${text}` : pathname);
  }

  const totalPages = data ? Math.max(1, Math.ceil(data.total / PAGE_SIZE)) : 1;

  return (
    <section className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h1 className="text-2xl font-semibold text-gray-900">Conversations</h1>
        {data ? <p className="text-sm text-gray-500">{data.total} total</p> : null}
      </div>
      <div className="grid grid-cols-2 gap-2 rounded-lg border border-gray-200 bg-white p-3 sm:grid-cols-4">
        <label className="sr-only" htmlFor="c-escalated">Escalated</label>
        <select id="c-escalated" className={selectClass()} value={query.escalated ?? ""} onChange={(e) => update({ escalated: e.target.value })}>
          <option value="">All conversations</option>
          <option value="true">Escalated</option>
          <option value="false">Not escalated</option>
        </select>
        <label className="sr-only" htmlFor="c-language">Language</label>
        <input
          id="c-language"
          placeholder="Language (e.g. ur)"
          className={selectClass()}
          defaultValue={query.language}
          onBlur={(e) => update({ language: e.target.value.trim() })}
        />
        <label className="sr-only" htmlFor="c-from">From date</label>
        <input id="c-from" type="date" className={selectClass()} value={query.from ?? ""} onChange={(e) => update({ from: e.target.value })} />
        <label className="sr-only" htmlFor="c-to">To date</label>
        <input id="c-to" type="date" className={selectClass()} value={query.to ?? ""} onChange={(e) => update({ to: e.target.value })} />
      </div>

      {error ? <Alert>{error}</Alert> : null}
      {!data && !error ? (
        <Spinner label="Loading conversations…" />
      ) : data && data.items.length === 0 ? (
        <div className="rounded-lg border border-dashed border-gray-300 bg-white p-8 text-center text-sm text-gray-600">
          No conversations match.
        </div>
      ) : data ? (
        <>
          <div className="hidden overflow-x-auto rounded-lg border border-gray-200 bg-white md:block">
            <table className="min-w-full divide-y divide-gray-200 text-sm">
              <thead className="bg-gray-50 text-left text-xs font-semibold uppercase tracking-wide text-gray-500">
                <tr>
                  <th scope="col" className="px-3 py-2">Started</th>
                  <th scope="col" className="px-3 py-2">Language</th>
                  <th scope="col" className="px-3 py-2">Messages</th>
                  <th scope="col" className="px-3 py-2">Status</th>
                  <th scope="col" className="px-3 py-2">Ticket</th>
                  <th scope="col" className="px-3 py-2">👎</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-gray-100">
                {data.items.map((c) => (
                  <tr key={c.id} className="hover:bg-gray-50">
                    <td className="whitespace-nowrap px-3 py-2">
                      <Link href={`/dashboard/conversations/${c.id}`} className="text-brand-700 hover:underline">
                        {formatDateTime(c.created_at)}
                      </Link>
                    </td>
                    <td className="px-3 py-2">{c.language ?? "—"}</td>
                    <td className="px-3 py-2">{c.message_count}</td>
                    <td className="px-3 py-2 text-gray-700">
                      {c.status.replaceAll("_", " ").toLowerCase()}
                      {c.escalated ? <span className="ml-2 rounded bg-orange-50 px-1.5 text-xs text-orange-800">escalated</span> : null}
                    </td>
                    <td className="px-3 py-2">
                      {c.tickets.map((t) => (
                        <Link key={t.id} href={`/dashboard/tickets/${t.id}`} className="mr-2 text-brand-700 hover:underline">
                          {t.number}
                        </Link>
                      ))}
                      {c.tickets.length === 0 ? "—" : null}
                    </td>
                    <td className="px-3 py-2 text-gray-600">{thumbs(c.thumbs_down)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <ul className="space-y-2 md:hidden">
            {data.items.map((c) => (
              <li key={c.id}>
                <Link href={`/dashboard/conversations/${c.id}`} className="block rounded-lg border border-gray-200 bg-white p-3 hover:bg-gray-50">
                  <div className="flex justify-between text-sm">
                    <span className="font-medium text-gray-900">{formatDateTime(c.created_at)}</span>
                    <span className="text-gray-500">{c.language ?? "—"}</span>
                  </div>
                  <p className="mt-1 text-xs text-gray-500">
                    {c.message_count} messages · {c.status.replaceAll("_", " ").toLowerCase()}
                    {c.tickets.length ? ` · ${c.tickets.map((t) => t.number).join(", ")}` : ""}
                  </p>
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

export default function ConversationsPage() {
  return (
    <Suspense fallback={<Spinner label="Loading conversations…" />}>
      <ConversationsView />
    </Suspense>
  );
}
