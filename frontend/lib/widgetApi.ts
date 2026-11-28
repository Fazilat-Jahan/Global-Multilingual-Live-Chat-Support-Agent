import { getStoredSessionId, getStoredToken, wsUrlToHttpBase } from "./session";

/** Languages the backend accepts for ticket emails (spec 7.3); others → "en". */
const TICKET_LANGUAGES = ["en", "ur", "ur-Latn", "ar", "es", "fr", "hi"] as const;

export function browserTicketLanguage(): string {
  if (typeof navigator === "undefined") return "en";
  const tag = (navigator.language || "en").toLowerCase();
  const base = tag.split("-")[0];
  return (TICKET_LANGUAGES as readonly string[]).includes(base) ? base : "en";
}

export type FallbackTicketResult =
  | { ok: true; ticketNumber: string; alreadyExisted: boolean }
  | { ok: false; code: string; message: string; ticketNumber?: string };

interface ErrorBody {
  error?: { code?: string; message?: string; ticket_number?: string };
}

/**
 * Spec 6.1.1 / 20.3: deterministic ticket form used when every AI provider
 * is down. Requires the visitor's session token (Authorization: Bearer).
 */
export async function submitFallbackTicket(
  wsUrl: string,
  email: string,
  issue: string,
  language: string
): Promise<FallbackTicketResult> {
  const sessionId = getStoredSessionId();
  const token = getStoredToken();
  if (!sessionId) {
    return { ok: false, code: "UNAUTHORIZED", message: "Your chat session has expired. Please reload the chat." };
  }
  try {
    const response = await fetch(`${wsUrlToHttpBase(wsUrl)}/api/widget/fallback-ticket`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
      body: JSON.stringify({ session_id: sessionId, email, issue, language }),
    });
    if (response.status === 200 || response.status === 201) {
      const data = (await response.json()) as { status: string; ticket_number: string };
      return { ok: true, ticketNumber: data.ticket_number, alreadyExisted: data.status === "already_exists" };
    }
    const body = (await response.json().catch(() => ({}))) as ErrorBody;
    return {
      ok: false,
      code: body.error?.code ?? "TICKET_ERROR",
      message: body.error?.message ?? "We couldn't create your request right now. Please try again shortly.",
      ticketNumber: body.error?.ticket_number,
    };
  } catch {
    return { ok: false, code: "NETWORK", message: "Connection problem. Please try again." };
  }
}
