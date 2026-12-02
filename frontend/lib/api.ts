/**
 * Typed client for the staff dashboard API (spec 18.2).
 *
 * Every call goes through the same-origin Next.js rewrite `/api/backend/*`
 * (spec 4.3), so the httpOnly staff cookie is first-party and never visible
 * to JavaScript. Every request carries `X-Requested-With: dashboard` (the
 * backend's CSRF check, spec 18.5). A 401 outside the auth pages sends the
 * user to the login page, remembering where they were.
 */

const BASE = "/api/backend";
export const LOGIN_PATH = "/dashboard/login";

// --- types (mirror backend/api/staff/*.py response models) ---------------------------

export type StaffRole = "admin" | "agent";
export type TicketStatus = "OPEN" | "ASSIGNED" | "IN_PROGRESS" | "RESOLVED" | "CLOSED";
export type TicketPriority = "low" | "normal" | "high" | "urgent";
export type DeliveryStatus = "PENDING" | "SENT" | "FAILED";
export type ConversationStatus =
  | "ACTIVE"
  | "WAITING_FOR_USER"
  | "WAITING_FOR_HUMAN"
  | "ESCALATED"
  | "RESOLVED"
  | "CLOSED";

export const TICKET_STATUSES: TicketStatus[] = ["OPEN", "ASSIGNED", "IN_PROGRESS", "RESOLVED", "CLOSED"];
export const TICKET_PRIORITIES: TicketPriority[] = ["low", "normal", "high", "urgent"];

export interface StaffMe {
  id: string;
  email: string;
  name: string;
  role: StaffRole;
  last_login_at: string | null;
}

export interface StaffUser extends StaffMe {
  is_active: boolean;
  created_at: string;
}

export interface Page<T> {
  items: T[];
  page: number;
  page_size: number;
  total: number;
}

export interface TicketSummary {
  id: string;
  number: string;
  status: TicketStatus;
  priority: TicketPriority;
  customer_email: string | null;
  customer_name: string | null;
  customer_language: string;
  summary: string;
  assigned_to: string | null;
  assignee_name: string | null;
  customer_email_status: DeliveryStatus;
  team_notification_status: DeliveryStatus;
  created_at: string;
  updated_at: string;
  resolved_at: string | null;
}

export interface TranscriptMessage {
  id: string;
  role: string;
  content: string | null;
  agent: string | null;
  created_at: string;
  is_deleted: boolean;
}

export interface TicketNote {
  id: string;
  author_id: string | null;
  author_name: string | null;
  body: string;
  created_at: string;
}

export interface TicketEvent {
  id: string;
  event_type: string;
  actor_id: string | null;
  actor_name: string | null;
  old_value: string | null;
  new_value: string | null;
  created_at: string;
}

export interface TicketDetail extends TicketSummary {
  conversation_id: string | null;
  issue_description: string | null;
  reason: string;
  team_email_status: DeliveryStatus | null;
  team_slack_status: DeliveryStatus | null;
  transcript: TranscriptMessage[];
  notes: TicketNote[];
  events: TicketEvent[];
}

export interface LinkedTicket {
  id: string;
  number: string;
  status: TicketStatus;
}

export interface ConversationSummary {
  id: string;
  created_at: string;
  updated_at: string;
  language: string | null;
  status: ConversationStatus;
  escalated: boolean;
  message_count: number;
  thumbs_down: number | null;
  tickets: LinkedTicket[];
}

export interface ConversationDetail extends ConversationSummary {
  transcript: TranscriptMessage[];
}

export interface ProviderStatus {
  position: number;
  name: string;
  model: string;
  tier: string;
  state: "ok" | "cooling" | "open";
  reason: string | null;
  available_again_at: string | null;
  requests_today: number;
  failures_today: number;
}

// --- errors ---------------------------------------------------------------------------

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
    readonly retryAfterSeconds?: number
  ) {
    super(message);
    this.name = "ApiError";
  }
}

interface ErrorBody {
  error?: { code?: string; message?: string };
}

const GENERIC_ERROR = "Something went wrong. Please try again.";

function redirectToLogin(): void {
  if (typeof window === "undefined") return;
  const here = window.location.pathname + window.location.search;
  if (window.location.pathname.startsWith(LOGIN_PATH)) return;
  window.location.assign(`${LOGIN_PATH}?next=${encodeURIComponent(here)}`);
}

type Query = Record<string, string | number | boolean | null | undefined>;

function withQuery(path: string, query?: Query): string {
  if (!query) return path;
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value !== undefined && value !== null && value !== "") params.set(key, String(value));
  }
  const text = params.toString();
  return text ? `${path}?${text}` : path;
}

interface RequestOptions {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  body?: unknown;
  query?: Query;
  /** Auth pages handle 401 themselves instead of redirecting. */
  noAuthRedirect?: boolean;
}

export async function apiRequest<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const { method = "GET", body, query, noAuthRedirect = false } = options;
  let response: Response;
  try {
    response = await fetch(`${BASE}${withQuery(path, query)}`, {
      method,
      credentials: "same-origin",
      headers: {
        "X-Requested-With": "dashboard",
        ...(body !== undefined ? { "Content-Type": "application/json" } : {}),
      },
      body: body !== undefined ? JSON.stringify(body) : undefined,
      cache: "no-store",
    });
  } catch {
    throw new ApiError(0, "NETWORK_ERROR", "Can't reach the server. Check your connection.");
  }

  if (response.status === 401 && !noAuthRedirect) {
    redirectToLogin();
  }
  if (!response.ok) {
    let code = "HTTP_" + response.status;
    let message = GENERIC_ERROR;
    try {
      const data = (await response.json()) as ErrorBody;
      code = data.error?.code ?? code;
      message = data.error?.message ?? message;
    } catch {
      // Non-JSON error (e.g. proxy failure): keep the generic message.
    }
    const retry = Number(response.headers.get("Retry-After"));
    throw new ApiError(response.status, code, message, Number.isFinite(retry) && retry > 0 ? retry : undefined);
  }
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

// --- auth -------------------------------------------------------------------------------

export const authApi = {
  login: (email: string, password: string) =>
    apiRequest<StaffMe>("/api/staff/auth/login", {
      method: "POST",
      body: { email, password },
      noAuthRedirect: true,
    }),
  logout: () => apiRequest<void>("/api/staff/auth/logout", { method: "POST", noAuthRedirect: true }),
  me: () => apiRequest<StaffMe>("/api/staff/auth/me", { noAuthRedirect: true }),
  updateMe: (body: { name?: string; current_password?: string; new_password?: string }) =>
    apiRequest<StaffMe>("/api/staff/auth/me", { method: "PATCH", body }),
  requestReset: (email: string) =>
    apiRequest<{ status: string; message: string }>("/api/staff/auth/password-reset/request", {
      method: "POST",
      body: { email },
      noAuthRedirect: true,
    }),
  confirmReset: (token: string, newPassword: string) =>
    apiRequest<{ status: string }>("/api/staff/auth/password-reset/confirm", {
      method: "POST",
      body: { token, new_password: newPassword },
      noAuthRedirect: true,
    }),
};

// --- tickets / conversations / users / llm ------------------------------------------------

export interface TicketListQuery extends Query {
  status?: TicketStatus | "";
  priority?: TicketPriority | "";
  language?: string;
  assignee?: string;
  q?: string;
  from?: string;
  to?: string;
  sort?: string;
  page?: number;
  page_size?: number;
}

export const ticketsApi = {
  list: (query: TicketListQuery) => apiRequest<Page<TicketSummary>>("/api/staff/tickets", { query }),
  get: (id: string) => apiRequest<TicketDetail>(`/api/staff/tickets/${encodeURIComponent(id)}`),
  update: (id: string, body: { status?: TicketStatus; priority?: TicketPriority; assigned_to?: string | null }) =>
    apiRequest<{ id: string; status: TicketStatus; priority: TicketPriority }>(
      `/api/staff/tickets/${encodeURIComponent(id)}`,
      { method: "PATCH", body }
    ),
  addNote: (id: string, body: string) =>
    apiRequest<TicketNote>(`/api/staff/tickets/${encodeURIComponent(id)}/notes`, { method: "POST", body: { body } }),
  resendConfirmation: (id: string) =>
    apiRequest<{ status: string }>(`/api/staff/tickets/${encodeURIComponent(id)}/resend-confirmation`, {
      method: "POST",
    }),
  deleteCustomerData: (id: string) =>
    apiRequest<{ status: string; messages_erased: number }>(
      `/api/staff/tickets/${encodeURIComponent(id)}/customer-data`,
      { method: "DELETE" }
    ),
};

export interface ConversationListQuery extends Query {
  status?: ConversationStatus | "";
  language?: string;
  escalated?: "true" | "false" | "";
  from?: string;
  to?: string;
  sort?: string;
  page?: number;
  page_size?: number;
}

export const conversationsApi = {
  list: (query: ConversationListQuery) =>
    apiRequest<Page<ConversationSummary>>("/api/staff/conversations", { query }),
  get: (id: string) => apiRequest<ConversationDetail>(`/api/staff/conversations/${encodeURIComponent(id)}`),
};

export const usersApi = {
  list: () => apiRequest<StaffUser[]>("/api/staff/users"),
  invite: (body: { email: string; name: string; role: StaffRole }) =>
    apiRequest<StaffUser>("/api/staff/users", { method: "POST", body }),
  update: (id: string, body: { name?: string; role?: StaffRole; is_active?: boolean }) =>
    apiRequest<StaffUser>(`/api/staff/users/${encodeURIComponent(id)}`, { method: "PATCH", body }),
};

export const llmApi = {
  status: () => apiRequest<{ providers: ProviderStatus[] }>("/api/staff/llm/status"),
};
