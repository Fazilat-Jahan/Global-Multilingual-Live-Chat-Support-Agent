import type { TranscriptMessage } from "@/lib/api";

import { formatDateTime } from "./format";

/**
 * The customer conversation, shown unmodified (spec 18.1). `dir="auto"` on
 * every bubble so Urdu/Arabic render right-to-left and Roman Urdu/English
 * left-to-right, each by its own content.
 */
export function Transcript({ messages }: { messages: TranscriptMessage[] }) {
  if (messages.length === 0) {
    return <p className="text-sm text-gray-500">No messages in this conversation.</p>;
  }
  return (
    <ol className="space-y-3" aria-label="Conversation transcript">
      {messages.map((m) => {
        const customer = m.role === "user";
        return (
          <li key={m.id} className={`flex ${customer ? "justify-start" : "justify-end"}`}>
            <div
              className={`max-w-[85%] rounded-lg px-3 py-2 text-sm ${
                customer ? "bg-gray-100 text-gray-900" : "bg-brand-50 text-gray-900"
              }`}
            >
              <p className="mb-1 text-xs text-gray-500">
                {customer ? "Customer" : m.agent ?? "Assistant"} · {formatDateTime(m.created_at)}
              </p>
              {m.is_deleted || m.content === null ? (
                <p className="italic text-gray-500">Message removed (retention or data deletion).</p>
              ) : (
                <p dir="auto" className="whitespace-pre-wrap break-words">
                  {m.content}
                </p>
              )}
            </div>
          </li>
        );
      })}
    </ol>
  );
}
