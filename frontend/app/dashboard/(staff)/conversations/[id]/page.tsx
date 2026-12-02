"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";

import { formatDateTime, StatusBadge } from "@/components/dashboard/format";
import { Transcript } from "@/components/dashboard/Transcript";
import { Alert, Spinner } from "@/components/dashboard/ui";
import { ApiError, conversationsApi, type ConversationDetail } from "@/lib/api";

export default function ConversationDetailPage() {
  const params = useParams<{ id: string }>();
  const id = params?.id ?? "";
  const [conversation, setConversation] = useState<ConversationDetail | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    conversationsApi
      .get(id)
      .then(setConversation)
      .catch((err: unknown) => setError(err instanceof ApiError ? err.message : "Couldn't load this conversation."));
  }, [id]);

  return (
    <div className="space-y-4">
      <Link href="/dashboard/conversations" className="text-sm text-brand-700 hover:underline">
        ← Back to conversations
      </Link>
      {error ? <Alert>{error}</Alert> : null}
      {!conversation && !error ? <Spinner label="Loading conversation…" /> : null}
      {conversation ? (
        <>
          <header>
            <h1 className="text-2xl font-semibold text-gray-900">Conversation</h1>
            <p className="mt-1 text-sm text-gray-500">
              Started {formatDateTime(conversation.created_at)} · {conversation.language ?? "language unknown"} ·{" "}
              {conversation.message_count} messages · {conversation.status.replaceAll("_", " ").toLowerCase()}
            </p>
          </header>
          {conversation.tickets.length ? (
            <section className="rounded-lg border border-gray-200 bg-white p-4">
              <h2 className="mb-2 text-sm font-semibold uppercase tracking-wide text-gray-500">Linked ticket</h2>
              <ul className="space-y-1">
                {conversation.tickets.map((t) => (
                  <li key={t.id} className="flex items-center gap-2 text-sm">
                    <Link href={`/dashboard/tickets/${t.id}`} className="font-medium text-brand-700 hover:underline">
                      {t.number}
                    </Link>
                    <StatusBadge status={t.status} />
                  </li>
                ))}
              </ul>
            </section>
          ) : null}
          <section className="rounded-lg border border-gray-200 bg-white p-4">
            <h2 className="mb-3 text-sm font-semibold uppercase tracking-wide text-gray-500">Transcript</h2>
            <Transcript messages={conversation.transcript} />
          </section>
        </>
      ) : null}
    </div>
  );
}
