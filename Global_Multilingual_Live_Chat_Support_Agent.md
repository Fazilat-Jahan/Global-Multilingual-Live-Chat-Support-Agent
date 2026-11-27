# Global Multilingual Live Chat Support Agent

## Production-Grade Product — Build Plan & Technical Specification

**Version:** 2.0
**Supersedes:** v1.0 (orders/verification scope, no dashboard)
**Target:** A sellable, embeddable AI support worker, deployed as one isolated instance per client business.
**Primary Goal:** Any business can paste one `<script>` tag into its website and get a multilingual AI support agent that answers from the business's own knowledge base, creates support tickets when a human is needed, and gives the business's support team a dashboard to manage those tickets.

---

## 0. What Changed From v1.0 (Read First)

This is a **brownfield** spec. Most of the v1.0 system is already built and working (see the Development Phases table in `CLAUDE.md`, phases 1–18). v2.0 changes the product scope and adds the pieces needed to sell it.

| Area | v1.0 | v2.0 |
|---|---|---|
| Agents | Triage, RAG, **Action**, Escalation | Triage, RAG, Escalation (**Action Agent removed**) |
| Order lookup / refund status | Action Agent tools + order-ID/email verification | **Removed.** Order-tracking questions are answered by RAG from a KB document that points the customer to the courier's tracking page |
| Mid-conversation verification (spec 4.1) | Built (Phase 11) | **Removed** (nothing protected is left to verify) |
| Escalation | Ticket + team notification; customer told "Email/WhatsApp" | AI **collects the customer's email and issue**, creates a ticket, **emails the customer a confirmation** in their language, notifies the team, and the ticket **appears in the dashboard** |
| Human dashboard | Out of scope (read-only ticket API only) | **In scope:** login, tickets, conversations, knowledge base management, widget settings, analytics, staff users |
| Knowledge base storage | Markdown files in the repo | **Stored in Postgres**, editable/uploadable from the dashboard (files in the repo still supported as a seed) |
| Widget | iframe + loader (Phase 12) | Same, plus **dashboard-driven customization**, RTL support, quick questions, answer feedback, and per-platform install guides |
| Email | Generic SMTP | **Brevo SMTP relay** by default (free tier), any SMTP provider swappable by env vars |
| LLM availability | One model + circuit breaker → "temporary difficulties" message | **Ordered multi-provider fallback chain**: 1 paid primary + free fallbacks (Gemini free key, Groq, OpenRouter free incl. DeepSeek). If the primary's quota runs out or it errors, the next model answers **in the same turn**, so the customer still gets an instant reply (section 6.1.1) |
| Tenancy | Single-tenant per deployment, `tenant_id` everywhere | **Unchanged and confirmed:** one isolated deployment per client. `TENANT_ID` = the client's slug |

**Rule change for builders:** v1.0's `CLAUDE.md` rule "never touch files belonging to phases 1–10" is **superseded** for the v2.0 phases (19+). Removing the Action Agent and redesigning escalation necessarily edits existing files (`triage.py`, `escalation.py`, `support_tools.py`, `guardrails/tools.py`, etc.). Edit only what a phase requires; do not re-scaffold or rewrite working subsystems.

---

## 1. Project Overview

### Product

A production-grade, multilingual AI support worker that a business embeds on its website as a small chat widget, plus a support dashboard for the business's staff.

A website visitor opens the widget and talks to the AI in their own language, without logging in. The system:

- Detects the visitor's language and always responds in it
- Understands intent and routes to the right specialist agent via native Agents SDK handoffs
- Answers FAQ / policy / product questions **only** from the business's knowledge base (RAG), never inventing answers
- When a human is needed, collects the customer's email and issue, opens a ticket, emails the customer a confirmation, and notifies the support team
- Gives the support team a dashboard to work tickets, read full conversations, manage the knowledge base, customize the widget, and see analytics
- Applies safety guardrails, rate limiting, and privacy-aware logging
- Survives reconnects and keeps conversation memory
- Is deployable for a new client in under an hour from a runbook

### There is no live human takeover inside the chat

Humans never type into the customer's chat widget. A human contacts the customer **outside** the chat, by email, using the ticket.

---

## 2. Product & Business Model

### 2.1 Single-tenant per client

Each client business gets its **own isolated deployment**:

```text
Client "Acme"                      Client "Zara Store"
─────────────────                  ───────────────────
Railway backend (acme)             Railway backend (zara)
Vercel frontend (acme)             Vercel frontend (zara)
Neon Postgres project (acme)       Neon Postgres project (zara)
Upstash Redis DB (acme)            Upstash Redis DB (zara)
Qdrant collection acme_kb          Qdrant collection zara_kb
Brevo account / sender (acme)      Brevo account / sender (zara)
Gemini API key (acme billing)      Gemini API key (zara billing)
```

- Isolation is by infrastructure, so cross-client data leakage is impossible by design.
- `tenant_id` columns, Redis key prefixes, and Qdrant collection names (built in Phase 17) stay in place as defence in depth. Set `TENANT_ID` to the client's slug (e.g. `acme`), not `default`.
- One codebase, one Git repo. Each client deployment is the same code with a different set of environment variables.
- Per-client Gemini keys keep LLM costs attributable to the right client.

### 2.2 Who uses the system

| User | Where | Login? |
|---|---|---|
| **Customer** (website visitor) | Chat widget on the client's site | No |
| **Support agent** (client's staff) | Dashboard | Yes (email + password) |
| **Admin** (client's owner/manager) | Dashboard | Yes, admin role |
| **Client's web developer** | Pastes the embed snippet | No (uses install guide) |
| **Operator** (you, the vendor) | Railway/Vercel/Neon consoles + CLI | Platform accounts |

---

## 3. Core User Experience

### 3.1 Customer journey

```text
1. Visitor opens the client's website
        ↓
2. Clicks the chat bubble (bottom-right/left, client's brand color)
        ↓
3. Anonymous signed session is created (no login)
        ↓
4. Greeting + 3–4 quick-question buttons appear
        ↓
5. Visitor types in any language (English, Urdu, Roman Urdu, Arabic, Spanish, …)
        ↓
6. Input guardrails validate the message
        ↓
7. Triage Agent → native SDK handoff
        ↓
   ┌──────────────┴──────────────┐
   ↓                             ↓
 RAG Agent                  Escalation Agent
 (FAQ / policy / product /  (human requested, unresolved,
  delivery time / returns /  complaint, sensitive)
  exchange / how to track)       │
   │                             ↓
   │                     Asks for email + issue
   │                             ↓
   │                     Ticket created → confirmation email
   │                     to customer → team notified →
   │                     visible in dashboard
   └──────────────┬──────────────┘
                  ↓
8. Output guardrail; response streamed to widget
        ↓
9. Conversation persisted; 👍/👎 feedback available on each answer
```

### 3.2 Support staff journey

```text
Team gets Slack/email alert "New ticket T-000142"
        ↓
Opens dashboard → Tickets → T-000142
        ↓
Sees: customer email, language, AI summary (in staff language),
full original-language transcript, priority
        ↓
Assigns to self → status IN_PROGRESS → adds internal note
        ↓
Replies to the customer from their own email client
(customer's confirmation email has Reply-To = client support inbox)
        ↓
Marks RESOLVED → CLOSED
```

### 3.3 Client developer journey

```text
Receives one line from the vendor:
<script src="https://chat.acme.com/widget-loader.js" async></script>
        ↓
Pastes it before </body> (or follows the WordPress / Shopify / Wix /
Webflow / Next.js guide)
        ↓
Done. Colors, logo, greeting, position are controlled from the dashboard.
```

---

## 4. Authentication Decisions

| Who | Mechanism |
|---|---|
| Customer in widget | **Anonymous** signed session token (HMAC-SHA256, 24h), already built (Phase 6, spec 12.1). No customer accounts, no customer verification. |
| Dashboard staff | Email + password. Password hashed with **argon2id** (or bcrypt). Server issues a **JWT in an httpOnly, Secure, SameSite=Lax cookie**. Session TTL `STAFF_SESSION_TTL_HOURS` (default 12). |
| Automation / CLI | `ADMIN_API_KEY` bearer (already built for re-ingestion and data deletion). |

### 4.1 Removed: customer verification

v1.0 section 4.1 (order ID + email verification) is removed together with the Action Agent. Nothing in v2.0 exposes customer-specific data to the chat, so no verification is required. The customer email collected during escalation is **contact information**, not a credential, and grants no access to anything.

### 4.2 Staff auth rules

- First admin is created by CLI: `python -m backend.scripts.create_admin --email owner@acme.com` (prompts for a password; never accepted as a command-line argument).
- Admins can invite/create agents, deactivate users, and reset roles. Agents cannot manage users or settings.
- Login is rate-limited: 5 failed attempts per email+IP per 15 minutes, then a 15-minute lockout for that pair.
- Password reset: time-limited (30 min), single-use token sent by email.
- Passwords: minimum 10 characters.
- Every staff action that changes data writes a `ticket_events` / audit row (who, what, when).

### 4.3 Dashboard ↔ API cookie topology

The dashboard (Vercel) and the API (Railway) are on different domains, so a browser will not reliably send a cross-site cookie. **The dashboard calls the API through Next.js rewrites** (`/api/backend/:path*` → `${BACKEND_URL}/:path*`). From the browser's point of view the dashboard and its API are then same-origin and the staff cookie is first-party.

The **widget does not use this proxy**, because Vercel rewrites cannot proxy WebSockets. The widget connects directly to the backend over WSS, and `ALLOWED_ORIGINS` must include the widget host (see 12.3).

---

## 5. High-Level Architecture

```text
   CLIENT WEBSITE                         CLIENT STAFF
 ┌──────────────────┐                   ┌──────────────────┐
 │ <script loader>  │                   │  Browser         │
 │  └─ iframe       │                   │  /dashboard      │
 │     /widget      │                   └────────┬─────────┘
 └────────┬─────────┘                            │ HTTPS (same-origin
          │ WSS + HTTPS                          │ via Next.js rewrites)
          ▼                                      ▼
 ┌─────────────────────────────────────────────────────────┐
 │                 Next.js frontend (Vercel)               │
 │   /widget (embeddable)        /dashboard (staff only)   │
 └────────┬───────────────────────────────┬────────────────┘
          │ WSS (direct)                  │ HTTPS
          ▼                               ▼
 ┌─────────────────────────────────────────────────────────┐
 │                  FastAPI backend (Railway)              │
 │  Session tokens · Rate limits · Guardrails · Staff auth │
 │  WebSocket handler · Staff APIs · Widget config API     │
 └────────┬───────────────┬──────────────┬─────────────────┘
          ▼               ▼              ▼
   OpenAI Agents SDK   Neon Postgres   Upstash Redis
   Triage → RAG        (durable)       (sessions, limits,
          → Escalation                  locks)
          │       │
          ▼       ▼
       Qdrant   Brevo SMTP ──► customer confirmation email
     (KB vectors)          └─► team email   + Slack webhook
```

### 5.1 Widget Embedding Mechanism

Built in Phase 12; v2.0 keeps the mechanism and adds configuration.

- The client's site loads `widget-loader.js` from the client's widget host. The loader creates a sandboxed iframe pointing at `/widget`.
- iframe attributes: `sandbox="allow-scripts allow-same-origin allow-forms allow-popups"`, `allow="clipboard-write"`.
- The session token is created and stored **inside** the iframe only. Nothing sensitive crosses `postMessage`; only `open` / `close` / `toggle` / `resize` / `unread` commands do, and they are origin-validated.
- `/widget` sends `Content-Security-Policy: frame-ancestors 'self' <WIDGET_ALLOWED_EMBEDDERS>`. In v2.0 the embedder list is **editable in the dashboard** (Widget Settings → Allowed websites) and stored in Postgres. The Next.js `/widget` route reads it from `GET /api/widget/config`, falling back to the env var. Do not use `X-Frame-Options: ALLOW-FROM`; it is deprecated and ignored by modern browsers.
- `/dashboard` sends `frame-ancestors 'none'` and `X-Robots-Tag: noindex`.
- Mobile (viewport < 768px): the iframe expands to full screen with a close control. This is already built and must be kept.
- Public loader API: `window.SupportChat.open()`, `.close()`, `.toggle()`. Already built.

**Correction to v1.0 §5.1:** v1.0 said the iframe is same-origin with the backend, so CORS does not apply. With the widget on Vercel and the API on Railway that is false. The widget host is a cross-origin caller of the API, so it **must** be in `ALLOWED_ORIGINS`.

---

## 6. Technology Stack

### Frontend
- Next.js + TypeScript (one app serving both `/widget` and `/dashboard`; keep the router convention the existing app already uses)
- Tailwind CSS
- WebSocket client (existing `frontend/lib/websocket.ts`)
- Charts in the dashboard: a lightweight library (e.g. Recharts)

### Backend
- Python 3.11+, FastAPI, Uvicorn, Pydantic, WebSockets
- SQLAlchemy (async) + Alembic
- `argon2-cffi` (password hashing), `PyJWT` (staff JWT), `email-validator` (email syntax + deliverability check)
- `pypdf` / `python-docx` for knowledge-base uploads

### Agent orchestration
- OpenAI Agents SDK: Agents, native handoffs, function tools, input/output/tool guardrails, sessions

### LLM
- **Primary (paid):** Gemini Flash through its OpenAI-compatible endpoint (see 6.1). The free tier's daily quota repeatedly broke live testing during v1.0, so the primary must be on a paid key.
- **Fallbacks (free):** any OpenAI-compatible Chat Completions provider with tool calling. Default chain: Gemini free key (separate Google project) → Groq free tier → OpenRouter `:free` models (e.g. DeepSeek). See 6.1.1.

### Embeddings
- `gemini-embedding-001` (3072 dimensions, multilingual)

### Data
- **Neon** Postgres: durable data
- **Upstash** Redis: sessions cache, rate limits, locks
- **Qdrant** Cloud: knowledge-base vectors

### Email
- **Brevo** SMTP relay (default). Free plan: 300 emails/day, no credit card. Each escalation sends 2 emails (customer + team), so the free plan covers about 150 escalations/day per client.
- Provider-agnostic: any SMTP service (Gmail Workspace, Resend, Amazon SES, Mailgun) can replace Brevo by changing the `SMTP_*` env vars only.

### Deployment
- Frontend: Vercel · Backend: Railway · Postgres: Neon · Redis: Upstash · Qdrant: Qdrant Cloud

---

## 6.1 Model Provider Setup (Gemini + OpenAI Agents SDK)

Defined **once** in `backend/model_provider.py` and imported everywhere.

```python
import os
from agents import AsyncOpenAI, OpenAIChatCompletionsModel, set_tracing_disabled

set_tracing_disabled(True)  # required: SDK would otherwise try to send traces to OpenAI

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
MODEL_NAME = os.getenv("MODEL_NAME", "gemini-flash-latest")  # read from env, never hardcoded

external_client = AsyncOpenAI(
    api_key=GEMINI_API_KEY,
    base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
)

gemini_model = OpenAIChatCompletionsModel(model=MODEL_NAME, openai_client=external_client)
```

Rules:
1. Always `OpenAIChatCompletionsModel` (Gemini's compatibility layer supports Chat Completions only).
2. Always `set_tracing_disabled(True)`.
3. `gemini_model` defined once; every `Agent(...)` gets `model=gemini_model`.
4. `Runner.run()` / `Runner.run_streamed()` in async code. Never `Runner.run_sync()` in async paths.
5. **`MODEL_NAME` must be read from the environment.** (v1.0's snippet hardcoded it, so the env var did nothing.) Docs, `.env.example`, and code must all state the same default.
6. In v2.0 the snippet above becomes provider **#1** of the fallback chain (6.1.1). Agents receive `model=chat_model`, the single `FallbackChatModel` instance defined in `model_provider.py`. The "define once, import everywhere" rule still holds; only the object changes.

### 6.1.1 Multi-model fallback chain (new, required)

**Goal:** a provider running out of quota, rate-limiting, timing out, or returning 5xx must never leave a customer without a reply. The next provider in the chain answers in the same turn, typically adding under 1–2 seconds.

**Chain (configured per client by env vars, 22.1):**

| # | Provider | Tier | Why it is in the chain |
|---|---|---|---|
| 1 | Gemini Flash (paid key) | Paid | Primary. Best quality, best Urdu/Arabic, highest limits |
| 2 | Gemini Flash (free key, separate Google project) | Free | Same model and prompts, so identical behavior. Its free daily quota covers most primary outages |
| 3 | Groq (e.g. `llama-3.3-70b-versatile`, or the current tool-capable model) | Free | Very fast, OpenAI-compatible, supports tool calling, no credit card. Free limits are per model and change; check the Groq console |
| 4 | OpenRouter `:free` model (e.g. a DeepSeek `:free` variant, or `openrouter/free`) | Free | Last resort. Limited to 20 requests/min and 50/day (1,000/day after a one-time $10 credit purchase). `:free` models rotate out without notice, so keep this last |
| (opt.) | DeepSeek official API | Paid, very cheap | DeepSeek's own API has **no free tier** (pay-as-you-go), but it costs very little. Use it as #2 when a client wants a cheap paid backup instead of free ones |

Any OpenAI-compatible Chat Completions endpoint with function calling can be added. Up to 5 providers.

**Implementation: `FallbackChatModel` (`backend/llm/fallback_model.py`)**
- Implements the Agents SDK `Model` interface (`get_response`, `stream_response`) and wraps an ordered list of `OpenAIChatCompletionsModel` instances, one per provider. Handoffs, tools, and guardrails stay exactly as they are; this is **not** custom routing, only model selection.
- **Per-provider health state** (in Redis, in-memory fallback): `ok` / `cooling` / `open`.
  - `429` with a quota/daily-limit message → `cooling` until `Retry-After` / `X-RateLimit-Reset` if given, else 15 min (free daily quotas: until 00:00 UTC of the provider, re-probed hourly).
  - `429` short-term rate limit → `cooling` for `Retry-After` (default 20 s).
  - 5xx / timeout / connection error → counts toward that provider's circuit breaker (5 failures in 60 s → `open` for 30 s, then one half-open probe). This replaces v1.0's single global breaker.
  - `401/403` (bad or revoked key) → `open` for 1 hour + ERROR log + team alert.
  - `400` from a request the model could not handle (e.g. tool-schema rejection) → try the next provider for this call only; do not mark the provider unhealthy.
- **Selection:** each model call goes to the first provider in order whose state is `ok` (or due for a half-open probe). `cooling`/`open` providers are skipped instantly, so a dead provider costs **zero** latency after the first failure.
- **Proactive budget:** each provider has optional `RPM`/`RPD` limits in config. A Redis counter skips a free provider *before* it would return 429.
- **Fast failover, not slow retries:** at most 1 quick retry on the same provider (only for timeouts/5xx, 300 ms delay), then move on. Per-attempt timeouts: time-to-first-token 8 s (primary) / 10 s (fallbacks), whole call 30 s.
- **Streaming:** if a provider fails **before** the first `response_delta` is sent, switch silently. If it fails **mid-stream**, send `response_retracted` (reason `provider_switch`, replacement `""`) and re-run that agent step on the next provider, streaming fresh deltas. The customer sees a short restart, never an error.
- **Per-provider request shaping:** config flags per provider (`supports_parallel_tool_calls`, `supports_strict_schema`, `max_output_tokens`, `temperature`), so `ModelSettings` fields a provider rejects are stripped for that provider only.
- **Mixed-provider turns are allowed:** e.g. Triage on #1, RAG step on #3 after #1 fails mid-turn. History is passed as standard Chat Completions messages; tool-call IDs must be provider-neutral strings (normalize if a provider rejects the format).
- **All providers down** (or all `cooling`/`open`): only then does the customer see the degraded message, in their language:
  > "I'm experiencing temporary difficulties. Please try again in a few moments, or I can connect you with a support agent."
  An escalation request still works in that state: the backend offers a minimal deterministic ticket form in the widget (email + issue) that does not need an LLM.
- **Quality guard on fallbacks:** the existing output guardrails (language consistency, leakage, safety) run on every provider's output. If a fallback answers in the wrong language, the existing retry/retraction path handles it.
- **Observability:** every assistant message stores `metadata.llm_provider` and `metadata.llm_model`. Metrics `llm_requests_total{provider,model,status}`, `llm_failover_total{from,to,reason}`. `/health` `llm` = `ok` (primary healthy), `degraded` (serving from a fallback), `down` (no provider available).
- **Alerting:** when traffic has been served by a fallback for more than 5 minutes, or a provider is `open` because of `401/403`, send one Slack/email alert to the team (max 1 per provider per hour) so the operator can top up or fix the paid key.

**Embeddings are different and cannot switch models.** Vectors from different embedding models live in different spaces, so a query embedded by model B cannot search a collection built with model A.
- Query embeddings use `gemini-embedding-001` on the **paid key**, falling back to the **same model on the free Gemini key** (identical vectors).
- Query embeddings are cached in Redis for 24 h (key = SHA-256 of normalized query), which also cuts quota use.
- If both keys fail, the RAG tool returns `KB_UNAVAILABLE`. The agent then says, in the customer's language, that it cannot reach the knowledge base right now and offers to create a ticket. Escalation needs no embeddings.

**Data-privacy note for clients:** some free tiers may log or use prompts for model improvement. Each provider's data policy must be reviewed, and the client told which providers are enabled (listed in the dashboard, 18.1). A client can disable any free provider by removing its env vars.

**Before a provider is enabled for a client** it must pass the routing + multilingual + escalation test suites when forced as the only provider (`LLM_FORCE_PROVIDER=<n>`, test/staging only). A provider that cannot hold the multilingual rule or call tools reliably stays out of the chain.

### 6.1.2 Tracing

OpenAI SDK tracing stays disabled. Tracing = `structlog` structured logs with a per-message `trace_id` (already built, Phase 8).

### 6.2 Database migrations (Alembic, already built)

- All schema changes go through Alembic (`backend/alembic.ini`, `backend/db/migrations/`).
- **Neon connection strings:** the app uses Neon's **pooled** URL (`DATABASE_URL`). Alembic uses the **direct, non-pooler** URL (`DATABASE_URL_DIRECT`; fall back to `DATABASE_URL` if unset). Migrations through PgBouncer's transaction pooler are unreliable.
- Always run Alembic from the project root, or with `DATABASE_URL` exported. Running from `cd backend` silently misses `.env` (v1.0 Phase 7 footgun).
- Production runs `alembic upgrade head` **exactly once** per deploy: Railway `releaseCommand` only. Remove duplicate migration runs from the Dockerfile `CMD` / Procfile if both exist.
- Destructive migrations (drop column/table) state so explicitly in the migration docstring.

---

## 7. Agent Architecture

Three customer-facing agents. Routing uses **native SDK `handoffs` only**. No if/else intent routing.

```text
Triage Agent ──handoff──► RAG Agent
     │                       │ (insufficient info / customer unhappy)
     │                       └──handoff──► Escalation Agent
     └──────────handoff─────────────────► Escalation Agent
```

### 7.1 Triage Agent (entry point)

- Detects language and intent.
- Routing:
  - FAQ, policy, product, pricing, delivery times, returns, exchanges, warranty, payment methods, "where is my order / how do I track" → **RAG Agent**
  - Explicit human request, complaint, angry customer, legal/safety issue, damaged/wrong item, payment dispute, anything the RAG Agent could not resolve → **Escalation Agent**
  - Greetings and small talk: Triage replies briefly itself and offers help; no handoff needed.
- Must not answer policy questions itself.

### 7.2 RAG Agent

- Tool: `search_knowledge_base(query)` (existing).
- Answers **only** from retrieved chunks. Never invents policy, prices, dates, or contact details.
- If retrieval returns nothing or is insufficient: says (in the customer's language) "I don't have enough information to answer that accurately", then either asks one clarifying question or offers to connect the customer with the support team (handoff to Escalation if they accept).
- When the search tool returns zero chunks, the backend records `metadata.rag_abstained = true` on the assistant message. This feeds the "Unanswered questions" analytics (18.6).
- **Order tracking:** answered from a KB document (e.g. `knowledge_base/policies/order-tracking.md`) that explains how to track with the courier, with the courier's tracking URL. The agent never claims to know a specific order's status.

### 7.3 Escalation Agent

Handles explicit human requests, unresolved questions, complaints, and sensitive cases.

**Tools:** `create_support_ticket(...)`.

**Conversation flow:**

```text
1. Acknowledge, in the customer's language, that a human will help.
2. If not already given in the conversation, ask for:
     • email address (required)
     • a short description of the issue (required; if the conversation
       already makes it clear, summarize it and ask the customer to confirm)
     • name (optional; ask once, never insist)
3. Read the email back for confirmation if it looks unusual
   (e.g. "gmial.com"). Never guess or "fix" an email silently.
4. Call create_support_ticket.
5. On success, tell the customer (in their language):
     "Your request has been forwarded to our support team (ticket T-000142).
      We've sent a confirmation to <email>. Our team will contact you by email soon."
6. On a validation error (bad email), ask again. After 2 failed attempts,
   tell the customer they can reach the business at SUPPORT_REPLY_TO.
7. On a rate-limit/duplicate result, tell the customer their existing ticket number.
```

**`create_support_ticket` signature (what the LLM sees):**

```python
@function_tool
async def create_support_ticket(
    ctx: RunContextWrapper[SupportContext],
    customer_email: str,
    issue_description: str,
    summary_for_staff: str,
    customer_language: str,
    priority: str = "normal",
    customer_name: str | None = None,
) -> str:
    """Create a support ticket so a human agent can contact the customer by email.

    Args:
        customer_email: Email address exactly as the customer typed it.
        issue_description: The customer's issue in their own words/language.
        summary_for_staff: 1–3 sentence neutral summary of the issue IN ENGLISH
            for the support team (or the configured staff language).
        customer_language: Language code of the customer, e.g. "en", "ur",
            "ur-Latn" (Roman Urdu), "ar", "es", "fr".
        priority: "low", "normal", "high", or "urgent". Use "high" for
            complaints/damaged items, "urgent" only for safety/legal issues.
        customer_name: Customer's name if they gave it, otherwise omit.
    """
```

**What the backend does (deterministic, not the LLM).** The tool guardrail runs first:

1. Validate `customer_email` with `email-validator` (syntax + domain deliverability). Reject → structured `TICKET_INVALID_EMAIL` result.
2. Validate `customer_language` against an allowlist; unknown → `"en"`.
3. Validate `priority` against the enum; unknown → `"normal"`.
4. Length limits: `issue_description` ≤ 2,000 chars, `summary_for_staff` ≤ 600 chars, name ≤ 100 chars.
5. Abuse limits (Redis, see 13.1): per session, per IP, per email. If the session already has an `OPEN`/`ASSIGNED`/`IN_PROGRESS` ticket, return `TICKET_ALREADY_EXISTS` with its number instead of creating a duplicate.
6. Strip control characters and HTML from all text fields.

Then the service runs:

7. Insert the ticket (status `OPEN`, human-readable number `T-000142`), link it to the conversation, write a `ticket_events` row `created`.
8. Mark the conversation `ESCALATED` (`escalated_at` set).
9. Send emails **after commit, asynchronously** (fire-and-forget with retries, 14.1):
   - **Customer confirmation** in `customer_language` (17.2)
   - **Team notification** email to `ESCALATION_EMAIL_TO` + Slack Block Kit message, both with a **dashboard deep link** `${DASHBOARD_URL}/dashboard/tickets/<id>`
10. Record per-channel delivery status on the ticket. Failures never block the ticket or the chat reply; the reconciliation task retries them (already built, Phase 7).
11. Return `TICKET_CREATED: T-000142` to the agent.

**After escalation the chat stays usable.** The customer can keep asking FAQ questions. New messages are appended to the same conversation and appear in the ticket's transcript in the dashboard.

### 7.4 Multilingual rule (repeat in every agent)

Each of Triage, RAG, and Escalation includes, verbatim:

> Always respond in the same language the user wrote in, unless the user explicitly requests another language.

Handoffs replace the active instructions, so this cannot live in Triage only.

### 7.5 Removed in v2.0

- `backend/agents/action.py` (Action Agent)
- `backend/tools/order_tools.py` (`lookup_order_status`, `check_refund_status`)
- `backend/auth/verification.py`, `backend/services/verification_service.py`, `backend/tools/verification_tools.py`
- `authorize_order_access` / `get_order_owner` and the `VERIFICATION_REQUIRED` challenge in `backend/guardrails/tools.py` / `backend/auth/authorization.py`
- `SupportContext.verified_customer_ids` and its per-turn Redis hydration
- Related tests and evaluation cases (order routing cases in `evaluation/routing_cases.json`, verification tests/harness)

Before deleting, tag the repo (`git tag v1-with-orders`) so the feature can be restored later. Keep the generic tool-guardrail framework; it now protects `create_support_ticket`.

---

## 8. Tool Security Model

The LLM only **requests** actions. Backend code decides.

```text
LLM → Tool request → Tool guardrail (validation, abuse limits)
    → Service (DB transaction) → Side effects after commit (email/Slack)
```

In v2.0 the only side-effecting tool is `create_support_ticket`. Rules:
- Never trust any tool argument: validate, normalize, and bound it.
- The LLM never chooses email recipients other than the customer's own address, and never writes email bodies. Customer-facing email text comes from fixed templates (17.2). This prevents prompt-injection from turning the system into a spam relay.
- Tool results returned to the LLM are short structured strings (`TICKET_CREATED: …`, `TICKET_INVALID_EMAIL`, `TICKET_ALREADY_EXISTS: …`, `TICKET_RATE_LIMITED`), never raw exceptions.

---

## 9. Guardrails

Already built (Phases 4, 14). Kept unchanged except where noted.

- **Input guardrails** (before Triage): prompt injection, abuse, length, unsupported requests (incl. file attachments).
- **Output guardrails** (final output): safety, language consistency, policy compliance, leakage of tracebacks/keys/DB URLs/system prompts.
- **Tool guardrails:** around `create_support_ticket` (section 7.3).

### 9.1 Input limits (enforced in the WebSocket handler before any LLM call)

| Parameter | Limit | On exceed |
|---|---|---|
| Single message | 2,000 characters | Friendly error |
| Frame payload | 8 KB | Frame rejected |
| Messages per conversation | 200 | Auto-close with a message suggesting a new conversation |
| History sent to LLM | 50 most recent messages | FIFO truncation |
| Attachments | Not supported | Rejected with explanation |

v2.0 requires **an automated test for each row** of this table. v1.0 lists them but never verified them.

### 9.2 Streaming + output guardrail

Post-completion check; on block, send `response_retracted {reason, replacement}`, persist only the replacement. Already built (Phase 14).

---

## 10. Multilingual Strategy

- No translation agent. Every agent carries the multilingual rule (7.4).
- Cross-lingual retrieval via `gemini-embedding-001`: the KB can be in English (or the client's language) while customers ask in any language.
- Supported/tested languages at minimum: English, Urdu, Roman Urdu, Arabic, Spanish, French, Hindi.
- **Staff language:** AI summaries for the dashboard are written in `STAFF_LANGUAGE` (default `en`). The original customer transcript is always shown unmodified.
- **RTL in the widget** (new):
  - Each message bubble and the input use `dir="auto"` so Urdu/Arabic render right-to-left and English left-to-right, even mixed in one conversation.
  - Load **Noto Nastaliq Urdu** and **Noto Naskh Arabic** web fonts via `unicode-range` so they download only when needed.
  - The widget chrome (header, buttons) follows `document.dir`, set from the widget's default language setting.

---

## 11. Session Architecture

Already built (Phase 5). Summary:

- Conversation states: `ACTIVE`, `WAITING_FOR_USER`, `WAITING_FOR_HUMAN`, `ESCALATED`, `RESOLVED`, `CLOSED`.
  - In v2.0, when staff mark a ticket `RESOLVED`/`CLOSED` in the dashboard, the linked conversation moves to `RESOLVED`/`CLOSED` too (if it is not already closed).
- Postgres = source of truth; Redis = cache with sliding TTL; in-memory LRU fallback if Redis is down.
- Expiry: anonymous 24h inactivity / 30 days max lifetime; cleanup task every 6h.
- The widget keeps the session token in the iframe's `localStorage`, so the conversation survives page navigation and reloads on the client's site. Browsers partition iframe storage per top-level site, which is the desired behavior here.

### 11.1 Data models (v2.0)

Existing: `Conversation`, `Message`, `Ticket`, `KnowledgeDocument`. All tables keep `tenant_id`.

**Ticket (changed):**
| Column | Type | Notes |
|---|---|---|
| id | UUID | PK |
| number | int, unique | Sequence; displayed as `T-000142` |
| conversation_id | FK | |
| status | enum | `OPEN`, `ASSIGNED`, `IN_PROGRESS`, `RESOLVED`, `CLOSED` |
| priority | enum | `low`, `normal`, `high`, `urgent` |
| customer_email | text | **New.** Required |
| customer_name | text, nullable | **New** |
| customer_language | text | **New** |
| issue_description | text | **New.** Customer's own words |
| summary | text | Staff-language summary |
| reason | text | Escalation reason category |
| assigned_to | FK staff_users, nullable | Was free text |
| customer_email_status | enum | **New.** `PENDING`/`SENT`/`FAILED` |
| team_notification_status | enum | Rename of v1 `notification_status` |
| notification_retry_count | int | Existing |
| created_at, updated_at, resolved_at | timestamps | |
| tenant_id | text | |

`customer_reference` (v1) is migrated into `customer_email` where it holds an email, then dropped (destructive migration, documented).

**New tables:**

```text
staff_users       id, email (unique), name, password_hash, role (admin|agent),
                  is_active, last_login_at, created_at, tenant_id

ticket_notes      id, ticket_id, author_id, body, created_at, tenant_id
                  (internal only; never sent to the customer)

ticket_events     id, ticket_id, actor_id (nullable = system), event_type
                  (created|status_changed|assigned|priority_changed|note_added|
                  email_sent|email_failed), old_value, new_value, created_at, tenant_id
                  → this is the audit log; RETENTION_AUDIT_DAYS applies

widget_settings   single row per tenant: business_name, primary_color, text_color,
                  logo_url, position (bottom-right|bottom-left), greeting,
                  quick_questions (JSON array, max 4), default_language,
                  allowed_embed_origins (JSON array), show_powered_by (bool),
                  updated_at, updated_by

message_feedback  id, message_id (unique), rating (up|down), comment (nullable,
                  ≤ 500 chars), created_at, tenant_id

llm_usage_daily   date, provider, model, requests, failovers_in, input_tokens,
                  output_tokens, primary key (date, provider, model, tenant_id)

password_reset_tokens  id, staff_user_id, token_hash, expires_at, used_at
```

**KnowledgeDocument (changed):** add `title`, `category`, `language`, `content` (text), `source_type` (`file`|`upload`|`editor`), `original_filename`, `updated_by`. See 19.3.

---

## 12. WebSocket Architecture

Already built (Phases 6, 14, 15). Stable event protocol:

```text
connected · message_received · agent_started · agent_handoff · tool_started ·
tool_completed · response_delta · response_completed · response_retracted ·
message_queued · request_cancelled · escalation · error
```

- `response_completed` and `escalation` events carry the persisted `message_id` (needed for 👍/👎 feedback) and, on escalation, `ticket_number`.
- Heartbeat: ping every 30s, 10s pong window, close `1001` after 3 misses (built).
- Client reconnect: immediate, then 1s/2s/4s/8s… max 30s, **max 10 attempts**, then show "Connection lost — tap to retry".
- Reconnect restores state by reloading the conversation history from Postgres. v1.0's `last_message_id` replay is formally dropped: full reload already gives no lost and no duplicate messages.
- Single active request per session, max 2 queued, `cancel_request` supported (built).

### 12.1 Persistence ordering (bug fix, required)

v1.0 had a race: on fast-failing turns the client could receive `response_completed` before the turn was persisted, and one live run lost both messages. v2.0 ordering:

```text
user_message received → persist user Message (commit) → send message_received
→ run agents / stream deltas → persist assistant Message (commit)
→ send response_completed (with message_id)
```

Error paths follow the same rule: persist, then send the terminal event.

### 12.2 Authentication

Anonymous signed token on upgrade (`?token=`), close `4401` on failure (built). `SESSION_SECRET` is mandatory in production.

### 12.3 CORS & origin policy

- `ALLOWED_ORIGINS` = the **widget host** (e.g. `https://chat.acme.com`) plus the dashboard host if different. **Not** the client's marketing site: the client's site only loads a script and an iframe from the widget host and never calls the API itself.
- CORS headers: allow-origin from the list (never `*`), methods `GET, POST, PUT, PATCH, DELETE, OPTIONS`, headers `Content-Type, Authorization`, max-age 86400. Credentials allowed only for dashboard routes.
- Non-allowed origins → 403; disallowed WS upgrades refused (built, `OriginPolicyMiddleware`).

---

## 13. Rate Limiting

Built (Phase 8) unless marked new.

| Scope | Limit | Window |
|---|---|---|
| Per IP (HTTP) | 60 requests | 1 min |
| Per session messages | 20 | 1 min |
| Per session messages | 200 | 1 hour |
| WebSocket connections per IP | 5 concurrent | — |
| Global LLM calls | 100 | 1 min (raise per client plan) |
| **Tickets per session** (new) | 2 | 24 h |
| **Tickets per IP** (new) | 5 | 1 h |
| **Tickets per customer email** (new) | 3 | 24 h |
| **Staff login failures per email+IP** (new) | 5 | 15 min |
| **Feedback per session** (new) | 1 per message | — |

- WS rejection: `{type:"error", code:"RATE_LIMITED", retry_after}`. HTTP: `429` + `Retry-After`.
- **Redis-down fallback (new, required):** an in-memory per-process sliding window takes over and logs a WARNING. v1.0 assigned this to Phase 8 but it was never built.
- The per-authenticated-customer scope from v1.0 is removed (there are no authenticated customers).

---

## 14. Error Handling

Never expose tracebacks, keys, DB errors, internal URLs, or prompts. Convert failures into safe, translated customer messages (built).

### 14.1 Timeouts & retries

| Operation | Timeout | Retries | Backoff |
|---|---|---|---|
| LLM call | 8–10 s to first token, 30 s total, per provider | 1 quick retry (timeout/5xx only), then **next provider** in the chain | 300 ms; no retry on 429 (fail over instantly) |
| Qdrant query | 5 s | 2 | 500 ms |
| Postgres query | 10 s | 0 (connection-level `pool_pre_ping`) | — |
| Redis op | 2 s | 1 | 200 ms, then in-memory fallback |
| Email (SMTP) / Slack | 10 s | 3 | 2 s / 4 s / 8 s, then reconciliation every 15 min (max 3 more) |

---

## 15. Observability

Built (Phase 8): `structlog` JSON logs with `trace_id` + `session_id`, `GET /metrics` (Prometheus), `GET /health` (`postgres`, `redis`, `qdrant`, `llm` → `ok|degraded|down`).

v2.0 additions:
- Log field `agent_name` on agent/tool log lines.
- Metrics: `tickets_created_total{priority}`, `emails_sent_total{kind,status}` (kind = customer|team), `feedback_total{rating}`, `staff_logins_total{result}`, `llm_requests_total{provider,model,status}`, `llm_failover_total{from,to,reason}`.
- **Token usage:** after each model call, read usage and upsert into `llm_usage_daily` **per provider + model**. Shown in the dashboard (18.6) so the operator knows each client's LLM cost and how much traffic fell back to free providers.

---

## 16. Privacy & Data Retention

Built (Phase 8), adjusted:

| Data | Retention | Action |
|---|---|---|
| Messages | `RETENTION_MESSAGES_DAYS` (90) | Soft delete: content nulled, metadata kept |
| Tickets | `RETENTION_TICKETS_DAYS` (365) | Hard delete (incl. notes; events anonymized) |
| Audit (`ticket_events`) | `RETENTION_AUDIT_DAYS` (365) | Hard delete |
| Redis | TTL | Auto-expire |

- Logs mask emails/phones/payment data (built).
- **Customer emails:** stored in `tickets.customer_email` (needed to contact the customer). In `messages.content` they are masked (existing `mask_emails`). Staff see the email on the ticket, not in the transcript.
- **Data deletion** (`POST /api/admin/data-deletion`, built) also nulls `customer_email`/`customer_name`/`issue_description` on the session's tickets. Also exposed in the dashboard (admin only): ticket → "Delete customer data".
- Qdrant holds only KB content, never customer data.
- The widget shows a one-line privacy notice with a link to the client's privacy policy (`privacy_url` in widget settings).

---

## 17. Email & Notifications

### 17.1 Transport

- SMTP via env vars. Default provider **Brevo**:
  - `SMTP_HOST=smtp-relay.brevo.com`, `SMTP_PORT=587` (STARTTLS)
  - `SMTP_USER` = Brevo SMTP login, `SMTP_PASSWORD` = Brevo SMTP key
- `EMAIL_FROM_ADDRESS` (e.g. `support@acme.com`) must be a **verified sender** in Brevo. For inbox placement, authenticate the client's domain (SPF + DKIM + DMARC DNS records) during onboarding (24.2).
- `EMAIL_FROM_NAME` (e.g. "Acme Support"), `SUPPORT_REPLY_TO` (client's real support inbox).
- Sending happens in a background task after DB commit. Never block a WebSocket turn on SMTP.

### 17.2 Customer confirmation email

- Sent to `customer_email` in `customer_language`.
- **Fixed templates, not LLM-written:** `backend/notifications/templates/customer_ticket_confirmation/{lang}.json` with `subject`, `body_text`, `body_html` placeholders. Ship `en`, `ur`, `ur-Latn`, `ar`, `es`, `fr`, `hi`; anything else falls back to `en`.
- Content: business name, ticket number, the customer's issue (HTML-escaped, truncated to 500 chars), "Our team will reply to this email", and a line saying "If you did not request this, you can ignore this email."
- `Reply-To: SUPPORT_REPLY_TO`, so a customer's reply lands in the client's inbox.
- Arabic and Urdu templates set `dir="rtl"` in the HTML.

### 17.3 Team notification

- Email to `ESCALATION_EMAIL_TO` (comma-separated allowed) and Slack Block Kit to `SLACK_WEBHOOK_URL` (optional).
- Contains: ticket number, priority, customer language, staff summary, customer email, **dashboard link**.
- Failure handling: per-channel status on the ticket; reconciliation every 15 min (built).

### 17.4 Staff emails

- Password reset and "you've been invited" emails reuse the same transport and templates directory (`staff_*`).

---

## 18. Support Dashboard

Route `/dashboard` in the Next.js app. Responsive (usable on a phone). Talks to `/api/staff/*` through the Next.js rewrite (4.3).

### 18.1 Pages

| Page | Contents | Role |
|---|---|---|
| **Login** / Forgot password | Email + password | — |
| **Overview** (home) | Today's open tickets, new tickets (24h), conversations (24h), AI-resolved rate, quick links, **AI model status strip** (each provider in the chain: ok / cooling / down, which one is serving now) | all |
| **Tickets** | Table: number, status, priority, customer email, language, summary (truncated), assignee, created. Filters: status, priority, language, assignee ("mine"), date range. Search: number, email, text. Sort. Pagination. Auto-refresh every 20s | all |
| **Ticket detail** | Header (number, status, priority, assignee controls); customer card (email + copy, name, language, "Open in email" `mailto:` link prefilled with subject `Re: [T-000142] …`); staff summary; customer's issue (original language); full conversation transcript with agent labels and timestamps; internal notes (add/list); event timeline; email delivery status with a "Resend confirmation" button | all (delete customer data: admin) |
| **Conversations** | All chats (not only escalated): date, language, message count, status, escalated?, 👎 count. Detail = transcript + link to ticket if any | all |
| **Knowledge Base** | Document list (title, category, language, chunks, last ingested, source); upload (`.md .txt .pdf .docx`, ≤ 5 MB); in-browser editor (title, category, language, markdown content); FAQ quick-add (question + answer → document); delete; "Sync knowledge base" button (incremental re-ingest) with last-run result; "Test a question" box that shows the top retrieved chunks and scores | admin |
| **Widget Settings** | Business name, logo upload, primary color, position, greeting, up to 4 quick questions, default language, privacy URL, allowed websites (embed origins), live preview of the widget, and **Install** tab with the copy-paste snippet + links to platform guides | admin |
| **Analytics** | Date-range charts: conversations/day, tickets/day, AI-resolved % (conversations without a ticket), escalation %, language breakdown, 👍/👎 ratio, **Unanswered questions** (latest messages where `rag_abstained` = true, grouped by similar text, each with "Add to knowledge base" shortcut), LLM requests/tokens/day **per provider** with estimated cost, **fallback rate** (% of answers served by a non-primary model) | admin (agents see a reduced version) |
| **Team** | List staff, invite (email), change role, deactivate | admin |
| **Account** | Change own name/password | all |

### 18.2 Staff API (FastAPI, all require staff JWT; `admin` where noted)

```text
POST   /api/staff/auth/login                 POST /api/staff/auth/logout
GET    /api/staff/auth/me
POST   /api/staff/auth/password-reset/request
POST   /api/staff/auth/password-reset/confirm
PATCH  /api/staff/auth/me                    (name, password change)

GET    /api/staff/tickets?status=&priority=&language=&assignee=&q=&from=&to=&page=&page_size=
GET    /api/staff/tickets/{id}               (ticket + transcript + notes + events)
PATCH  /api/staff/tickets/{id}               (status, priority, assigned_to)
POST   /api/staff/tickets/{id}/notes
POST   /api/staff/tickets/{id}/resend-confirmation
DELETE /api/staff/tickets/{id}/customer-data            [admin]

GET    /api/staff/conversations?...          GET /api/staff/conversations/{id}

GET    /api/staff/analytics/summary?from=&to=
GET    /api/staff/analytics/timeseries?metric=&from=&to=
GET    /api/staff/analytics/unanswered?from=&to=&limit=
GET    /api/staff/analytics/usage?from=&to=               [admin]
GET    /api/staff/llm/status                 (provider chain: name, model, tier, state, requests today; never keys)

GET    /api/staff/knowledge-base/documents                [admin]
POST   /api/staff/knowledge-base/documents   (multipart upload or JSON editor body) [admin]
GET    /api/staff/knowledge-base/documents/{id}           [admin]
PUT    /api/staff/knowledge-base/documents/{id}           [admin]
DELETE /api/staff/knowledge-base/documents/{id}           [admin]
POST   /api/staff/knowledge-base/sync        (incremental re-ingest; 409 if locked) [admin]
POST   /api/staff/knowledge-base/test-query               [admin]

GET    /api/staff/widget-settings            PUT /api/staff/widget-settings   [admin]
POST   /api/staff/widget-settings/logo       (image ≤ 500 KB, png/jpg/svg-sanitized/webp) [admin]

GET    /api/staff/users  POST /api/staff/users  PATCH /api/staff/users/{id}   [admin]
```

Rules:
- Every query filters by `tenant_id` (defence in depth).
- Pagination default 25, max 100.
- Responses never include `password_hash`, tokens, or internal error text.
- **The v1.0 `GET /tickets` read-only API is removed or moved behind staff auth.** An unauthenticated ticket list would expose customer emails.

### 18.3 Public API (no staff auth)

```text
POST /api/sessions/create                      (built)
GET  /api/widget/config                        (public, non-secret widget settings; cached 60 s)
POST /api/messages/{message_id}/feedback       (requires the session token; message must belong to the session)
```

### 18.4 Real-time

Dashboard lists poll every 20 s (simple and reliable). No dashboard WebSocket in v2.0.

### 18.5 Dashboard security

- Staff JWT in an httpOnly cookie; CSRF protection via SameSite=Lax plus a required custom header (`X-Requested-With: dashboard`) on state-changing requests.
- `frame-ancestors 'none'`, `noindex`.
- Role checks on the server for every endpoint (never rely on hiding buttons).
- Logo uploads: re-encode raster images; sanitize SVG or reject it.

### 18.6 Analytics definitions

- **AI-resolved %** = conversations in range with ≥ 1 assistant message and no ticket ÷ conversations in range.
- **Escalation %** = conversations with a ticket ÷ conversations.
- **Unanswered** = assistant messages with `metadata.rag_abstained = true`, paired with the preceding user message.
- **Estimated cost** = tokens × per-model price from `LLM_PRICE_INPUT_PER_1M` / `LLM_PRICE_OUTPUT_PER_1M` env vars (operator-set, since prices change).
- All computed with SQL aggregates on Postgres; no separate analytics stack.

---

## 19. Knowledge Base & RAG

### 19.1 Pipeline (built)

```text
Document → clean → chunk → metadata → gemini-embedding-001 → Qdrant
```

### 19.2 Actual parameters (authoritative; v1.0 §18.1 numbers were wrong or superseded)

| Setting | Value |
|---|---|
| Chunking | Paragraph splitter on `\n\n` + hard-slice fallback |
| Chunk size / overlap | 800 / 100 **characters** |
| Metadata | `document_id`, `chunk_index`, `source`, `title`, `category`, `language`, `product`, `version`, `created_at`, `updated_at`, `tenant_id` |
| Collection | `{tenant_id}_knowledge_base` |
| Vector size | 3072 |
| Distance | Cosine |
| HNSW | m=16, ef_construct=100 |
| Top-k | 5 |
| Score threshold | 0.6 (re-validate per client with the eval set; the dashboard "Test a question" tool helps) |

Every Qdrant query also passes a `tenant_id` payload filter (defence in depth).

### 19.3 Knowledge base storage (changed)

- Railway containers have ephemeral filesystems, so documents edited in the dashboard **must live in Postgres** (`knowledge_documents.content`), not on disk.
- Ingestion reads documents from Postgres. The repo's `knowledge_base/` folder becomes a **seed**: `python -m backend.rag.ingestion --seed-from knowledge_base/` imports files into Postgres (upsert by path/checksum), then ingests.
- Uploads: `.md`/`.txt` stored as-is; `.pdf` via `pypdf`, `.docx` via `python-docx`, converted to text and stored. Original file not kept. Max 5 MB; reject encrypted or image-only PDFs with a clear message.
- Saving, uploading, or deleting a document marks it dirty. "Sync knowledge base" (or an automatic incremental sync 30 s after the last change, debounced) re-ingests only changed documents. Built logic: SHA-256 checksum, Redis `reingest_lock:{tenant_id}`, per-document atomic chunk replacement.

### 19.4 Starter KB template for every new client

Ship `knowledge_base/_template/` with fill-in-the-blank documents the client completes during onboarding:
`about-us.md`, `contact.md`, `shipping-and-delivery-times.md`, `order-tracking.md` (courier name + tracking URL), `returns.md`, `exchanges.md`, `refunds.md`, `payment-methods.md`, `warranty.md`, `faq.md`, `products-overview.md`.

### 19.5 Evaluation

Keep `evaluation/rag_cases.json` (built). Per client, add 10–20 cases from their real KB before go-live and run `python -m evaluation.run_rag_eval`. Targets: retrieval ≥ 90%, abstention 100%, groundedness ≥ 95%.

---

## 20. Widget Productization

### 20.1 Embed snippet

```html
<script src="https://chat.acme.com/widget-loader.js" async></script>
```

- No API key in the snippet (single-tenant: the host *is* the client).
- Optional overrides: `data-position="bottom-left"`, `data-open="true"` (auto-open), `data-language="ur"`.
- The loader is a single vanilla-JS file, **< 10 KB gzipped**, no dependencies, `async`-safe, idempotent (loading it twice creates one widget), and never throws into the host page (all errors caught and logged to `console.debug`).
- Optional SPA helper: `window.SupportChat.open()` / `.close()` / `.toggle()` (built).

### 20.2 Configuration from the dashboard

The loader and `/widget` fetch `GET /api/widget/config`: colors, logo, position, greeting, quick questions, default language, privacy URL. Changing settings in the dashboard updates every site within 60 s, with no code change by the client's developer.

### 20.3 Widget UX requirements

- Launcher bubble with unread badge (count of assistant messages received while closed).
- Header: logo, business name, "Typically replies instantly", close/minimize.
- Greeting + quick-question chips (hidden after the first message).
- Streaming text with a typing indicator; markdown rendering limited to bold, italics, lists, and links (links open in a new tab with `rel="noopener noreferrer"`).
- 👍/👎 under each completed assistant message; 👎 optionally opens a one-line "What went wrong?" box.
- Escalation state: a distinct card showing the ticket number and "We'll email you at …".
- Error states: connection lost (retry), rate limited (countdown), degraded LLM (translated message + a simple "Leave your email and issue" ticket form that works without any LLM, 6.1.1).
- A provider switch mid-answer (`response_retracted`, reason `provider_switch`) clears the partial text and shows the typing indicator again, never an error.
- RTL support (section 10). Light/dark follows `prefers-color-scheme` with brand color preserved.
- Accessibility: keyboard reachable, focus trap while open, `aria-live="polite"` for new messages, labelled buttons, contrast ≥ 4.5:1 (warn in Widget Settings if the chosen color fails).
- Responsive: ≥ 768px → 380×600 floating panel (shrinks to fit viewport height); < 768px → full screen. Respect iOS safe-area insets; the input stays visible when the mobile keyboard opens.
- Performance: widget app JS ≤ 150 KB gzipped; nothing loads inside the iframe until the launcher is first opened (the loader renders the bubble itself).
- Optional "Powered by <your brand>" footer, toggleable per client (`show_powered_by`).

### 20.4 Install guides (shipped in `docs/install/`)

One short page each, with screenshots placeholders: `html.md`, `wordpress.md` (header/footer plugin or theme `footer.php`), `shopify.md` (theme.liquid before `</body>`), `wix.md` (Settings → Custom Code), `webflow.md` (Project Settings → Custom Code), `squarespace.md` (Code Injection), `nextjs-react.md` (`next/script` with `strategy="afterInteractive"`), `google-tag-manager.md`, plus `troubleshooting.md` (CSP `frame-src`/`script-src` additions, widget not showing, wrong origin).

### 20.5 Test matrix

Widget verified on: Chrome, Safari (macOS + iOS), Firefox, Edge, Samsung Internet, Chrome Android; embedded in a plain HTML page, a WordPress site, and a Shopify dev store; with RTL (Urdu/Arabic) conversations.

---

## 21. Testing Strategy

Keep all v1.0 suites (unit, integration, agents, guardrails, rag, load). v2.0 adds:

- **Escalation:** email collected → ticket row correct → customer email rendered in the right language → team email + Slack payload → conversation `ESCALATED` → duplicate-ticket and rate-limit paths → invalid email path.
- **Email templates:** every shipped language renders, RTL languages have `dir="rtl"`, HTML escaping of customer text.
- **Staff auth:** login, lockout, logout, password reset, role enforcement on every admin endpoint (agent → 403), cookie flags.
- **Staff APIs:** ticket filters/search/pagination, status transitions write `ticket_events`, notes, conversation-status sync, tenant filter present.
- **KB management:** upload each format, editor save, delete, sync, test-query, lock contention 409.
- **Widget config & feedback:** public config has no secret fields; feedback rejects foreign `message_id`.
- **Limits:** one test per row of 9.1 and each new rate-limit row in 13.
- **Persistence ordering:** a forced fast-failing turn still persists both messages before `response_completed`.
- **LLM fallback (fake providers, no network):** primary returns quota-429 → provider #2 answers in the same turn, total added latency < 1 s; a `cooling` provider is skipped without a request; proactive RPM budget skips a provider before 429; mid-stream failure → `response_retracted(provider_switch)` then fresh deltas from the next provider; `401` → `open` + alert; all providers down → translated degraded message + deterministic ticket form still works; mixed-provider turn (handoff after failover) completes; `metadata.llm_provider` recorded.
- **Embedding fallback:** paid embedding key fails → free key (same model) used; both fail → `KB_UNAVAILABLE` → agent offers a ticket; cached query embedding served from Redis.
- **Per-provider live gate:** routing + multilingual + escalation suites pass with `LLM_FORCE_PROVIDER` set to each enabled provider.
- **Agents (live LLM, run with a paid key):** FAQ → RAG; "where is my order" → RAG with tracking info; human request → Escalation asks for email; multilingual (en, ur, ur-Latn, ar, es, fr, hi) incl. language stability after handoff; no Action Agent remains.
- **Frontend:** Playwright E2E for widget (send, stream, escalate, reconnect, mobile viewport, RTL) and dashboard (login, ticket workflow, KB upload, settings preview).
- **Load:** 10 → 25 → 50 concurrent users, plus 20 concurrent escalations (email queue must not block chats).
- CI coverage gate stays ≥ 80% on unit + guardrail tests.

---

## 22. Scope

### MUST HAVE (v2.0)

**AI:** Triage + RAG + Escalation · native handoffs · multilingual in every agent · RAG grounding + abstention · session memory · ticket creation tool with guardrails
**Backend:** FastAPI + WebSocket · persistence ordering fix · staff auth · staff APIs · widget config API · rate limits (incl. ticket/login limits and Redis fallback) · retries/timeouts · health/metrics
**Data:** Neon Postgres · Upstash Redis · Qdrant · KB stored in Postgres
**Email:** Brevo SMTP · multilingual customer confirmation · team email + Slack · reconciliation
**Frontend:** embeddable widget (customizable, RTL, responsive, feedback) · dashboard (tickets, conversations, KB, widget settings, analytics, team)
**Security:** HTTPS/WSS · secrets via env · CSP frame-ancestors · CORS allowlist · role checks · privacy-aware logging · data deletion
**Ops:** CI · per-client deployment runbook · install guides · tests

### OUT OF SCOPE (v2.0)

- Order lookup, refunds, cancellations, any customer verification (tagged `v1-with-orders` for future)
- Live human chat inside the widget
- Replying to customers from inside the dashboard (staff use their own email client via `mailto:` / Reply-To). Candidate for v2.1
- Inbound email parsing into tickets
- WhatsApp / SMS / voice channels
- Multi-tenant SaaS (shared deployment), self-serve signup, billing
- Enterprise SSO, Kubernetes, multi-region
- Custom model training; advanced analytics platform

### 22.1 Environment variables

| Variable | Req. | Default | Description |
|---|---|---|---|
| `ENVIRONMENT` | Yes | `development` | `development` / `staging` / `production`. **Canonical name.** Code currently reads `APP_ENV`; accept `APP_ENV` as a deprecated alias for one release and log a warning |
| `TENANT_ID` | Yes (prod) | `default` | Client slug, e.g. `acme` |
| `BUSINESS_NAME` | Yes | — | Shown in emails; seeds widget settings |
| `LLM_1_NAME` … `LLM_5_NAME` | #1 Yes | `gemini-paid` | Label shown in dashboard/logs. Order = fallback order |
| `LLM_n_BASE_URL` | Yes per provider | #1: Gemini OpenAI-compat URL | e.g. `https://api.groq.com/openai/v1`, `https://openrouter.ai/api/v1` |
| `LLM_n_API_KEY` | Yes per provider | — | #1 = paid key. `GEMINI_API_KEY` is accepted as an alias for `LLM_1_API_KEY` |
| `LLM_n_MODEL` | Yes per provider | #1: `gemini-flash-latest` | `MODEL_NAME` accepted as an alias for `LLM_1_MODEL` |
| `LLM_n_TIER` | No | `paid` for #1, else `free` | Shown in dashboard |
| `LLM_n_RPM` / `LLM_n_RPD` | No | — | Proactive budget for free tiers |
| `LLM_n_FLAGS` | No | — | e.g. `no_parallel_tools,no_strict_schema` |
| `LLM_FORCE_PROVIDER` | No | — | Test/staging only: use just provider n. Refused in production |
| `FALLBACK_MODEL_NAME` | — | — | **Removed**, replaced by `LLM_2_*` … |
| `EMBEDDING_MODEL_NAME` | No | `gemini-embedding-001` | Same model for both keys |
| `EMBEDDING_API_KEY` | No | = `LLM_1_API_KEY` | Paid key for query embeddings |
| `EMBEDDING_FALLBACK_API_KEY` | No | — | Free Gemini key, **same model** |
| `DATABASE_URL` | Yes | — | Neon **pooled** URL (app) |
| `DATABASE_URL_DIRECT` | No | = `DATABASE_URL` | Neon **direct** URL (Alembic) |
| `REDIS_URL` | Yes | — | Upstash |
| `QDRANT_URL` / `QDRANT_API_KEY` | Yes / No | — | |
| `SESSION_SECRET` | Yes | — | ≥ 32 chars, widget session tokens |
| `STAFF_JWT_SECRET` | Yes | — | ≥ 32 chars, separate from `SESSION_SECRET` |
| `STAFF_SESSION_TTL_HOURS` | No | `12` | |
| `ADMIN_API_KEY` | Yes (prod) | — | CLI/automation |
| `ALLOWED_ORIGINS` | Yes | `http://localhost:3000` | Widget host (+ dashboard host if different) |
| `WIDGET_ALLOWED_EMBEDDERS` | No | — | Fallback if dashboard list is empty |
| `WIDGET_PUBLIC_URL` | Yes | — | e.g. `https://chat.acme.com` |
| `DASHBOARD_URL` | Yes | — | For deep links in emails |
| `BACKEND_URL` | Yes (frontend) | — | Target of Next.js rewrites |
| `NEXT_PUBLIC_WS_URL` | Yes (frontend) | — | `wss://…` backend URL for the widget |
| `SMTP_HOST` | Yes | `smtp-relay.brevo.com` | |
| `SMTP_PORT` | No | `587` | |
| `SMTP_USER` / `SMTP_PASSWORD` | Yes | — | Brevo SMTP login / key |
| `EMAIL_FROM_ADDRESS` | Yes | — | Verified sender |
| `EMAIL_FROM_NAME` | No | `BUSINESS_NAME` + " Support" | |
| `SUPPORT_REPLY_TO` | Yes | — | Client's real inbox |
| `ESCALATION_EMAIL_TO` | Yes | — | Team recipients (comma-separated) |
| `SLACK_WEBHOOK_URL` | No | — | |
| `STAFF_LANGUAGE` | No | `en` | Language of AI summaries |
| `LLM_PRICE_INPUT_PER_1M` / `LLM_PRICE_OUTPUT_PER_1M` | No | — | For cost estimates |
| `LOG_LEVEL` | No | `INFO` | |
| `RETENTION_MESSAGES_DAYS` / `_TICKETS_DAYS` / `_AUDIT_DAYS` | No | 90 / 365 / 365 | |
| `RATE_LIMIT_ENABLED` | No | `true` | |
| `RATE_LIMIT_WS_CONNECTIONS_PER_IP` | No | `5` | |
| `MAX_CONCURRENT_WS` | No | `1000` | Enforced in the WS handler (close `1013` when exceeded) |

### 22.2 Secrets

- Env vars only; `.env.example` and `deploy/.env.client.template` contain placeholders.
- In `production`, startup **refuses to boot** if any of these are missing or malformed: `LLM_1_API_KEY` (or `GEMINI_API_KEY`), any `LLM_n_*` provider defined with a missing base URL/key/model, `LLM_FORCE_PROVIDER` set, `SESSION_SECRET` (≥ 32), `STAFF_JWT_SECRET` (≥ 32), `ADMIN_API_KEY`, `DATABASE_URL`, `REDIS_URL`, `QDRANT_URL`, `SMTP_*`, `EMAIL_FROM_ADDRESS`, `TENANT_ID` ≠ `default`.
- Never logged, never in errors, never in `/health` or `/api/widget/config`.

### 22.3 Tenancy

Single-tenant per client (section 2.1). `tenant_id` remains on every table, Redis key prefix, Qdrant collection, and query filter.

---

## 23. Folder Structure (v2.0 additions marked `+`, removals `−`)

```text
backend/
  agents/        triage.py  rag.py  escalation.py   − action.py
  tools/         knowledge_search.py  support_tools.py   − order_tools.py  − verification_tools.py
  auth/          authentication.py  + staff_auth.py (hashing, JWT, role deps)
                 − verification.py   (authorization.py: order checks removed)
  api/           health.py  sessions.py  admin.py  metrics.py
                 + widget.py (public config, feedback)
                 + staff/ auth.py tickets.py conversations.py analytics.py
                          knowledge_base.py widget_settings.py users.py
                 − tickets.py (unauthenticated list)
  services/      session_service.py  conversation_service.py  escalation_service.py
                 rate_limit_service.py  retention_service.py  notification_reconciliation.py
                 + ticket_service.py  + kb_service.py  + analytics_service.py
                 + usage_service.py  + staff_service.py
                 − verification_service.py
  llm/           + fallback_model.py (FallbackChatModel)  + provider_config.py (env → chain)
                 + provider_health.py (per-provider state, budgets, alerts)
                 (model_provider.py builds the chain and exports chat_model)
  notifications/ + email.py  + slack.py
                 + templates/customer_ticket_confirmation/{en,ur,ur-Latn,ar,es,fr,hi}.json
                 + templates/team_ticket_notification/en.json
                 + templates/staff_invite/en.json  + templates/staff_password_reset/en.json
  rag/           (ingestion reads from Postgres; + extract.py for pdf/docx)
  scripts/       + create_admin.py
  db/migrations/versions/  + v2 migrations
  tests/         + unit/test_ticket_tool.py  + integration/test_staff_api.py  …

frontend/
  app|pages/widget/        (existing)
  app|pages/dashboard/     + login, forgot-password, (overview), tickets, tickets/[id],
                             conversations, conversations/[id], knowledge-base,
                             settings/widget, analytics, team, account
  components/              ChatWidget ChatWindow MessageList ChatInput (existing)
                           + widget/QuickQuestions FeedbackButtons EscalationCard
                           + dashboard/… (tables, filters, transcript, charts)
  lib/                     websocket.ts session.ts  + api.ts (dashboard client)
  public/widget-loader.js  (existing, extended)
  e2e/                     + Playwright specs

knowledge_base/_template/  + starter documents (19.4)
docs/install/              + platform install guides (20.4)
deploy/                    + client-onboarding-runbook.md  + .env.client.template
                           + client-onboarding-checklist.md
evaluation/                rag_cases.json routing_cases.json multilingual_cases.json
```

---

## 24. Per-Client Deployment

### 24.1 Provisioning runbook (`deploy/client-onboarding-runbook.md`)

Target: a new client live in **under 60 minutes** once their KB content is ready.

```text
 1. Pick slug (e.g. acme). Copy deploy/.env.client.template → secrets manager.
 2. Neon: new project "support-acme" → copy pooled + direct URLs.
 3. Upstash: new Redis DB "support-acme" → REDIS_URL.
 4. Qdrant Cloud: use the shared cluster (collection acme_knowledge_base) or a
    dedicated cluster for premium clients → QDRANT_URL/API_KEY.
 5. LLM chain:
      • Google Cloud project A, paid tier → LLM_1_* (+ EMBEDDING_API_KEY)
      • Google AI Studio project B, free key → LLM_2_* (+ EMBEDDING_FALLBACK_API_KEY)
      • Groq free account → LLM_3_*
      • OpenRouter account (optional $10 one-time credit for 1,000 free req/day) → LLM_4_*
      Check each free model still exists and supports tool calling; run the
      per-provider test gate (LLM_FORCE_PROVIDER) on staging.
 6. Brevo: create account (client-owned preferred), verify sender
    support@acme.com, add SPF/DKIM/DMARC DNS records, create SMTP key.
 7. Generate secrets: openssl rand -hex 32 (×3: SESSION_SECRET,
    STAFF_JWT_SECRET, ADMIN_API_KEY).
 8. Railway: new service from the repo, set env vars, deploy
    (releaseCommand runs alembic upgrade head). Add custom domain api.acme.com (optional).
 9. Vercel: new project from the repo, set BACKEND_URL, NEXT_PUBLIC_WS_URL,
    custom domain chat.acme.com. Set ALLOWED_ORIGINS on Railway to it.
10. python -m backend.scripts.create_admin --email owner@acme.com
11. Dashboard → Knowledge Base: upload client docs (from _template) → Sync.
    Run 10–20 eval questions in "Test a question".
12. Dashboard → Widget Settings: brand, greeting, quick questions,
    allowed websites = client's site(s).
13. Smoke test (24.3). Send the client the snippet + their platform's install guide.
```

### 24.2 Deliverability checklist

Sender verified · SPF includes Brevo · DKIM record verified · DMARC record present (`p=none` to start) · test confirmation email lands in Gmail/Outlook inbox (not spam).

### 24.3 Go-live smoke test (per client, in production)

1. Open the client's site on desktop and phone → widget shows the brand.
2. Ask an FAQ in English and in Urdu → grounded answers in each language.
3. Ask "where is my order?" → tracking instructions from KB.
4. Ask something not in the KB → abstains and offers support.
5. Ask for a human → asked for email → ticket number shown → confirmation email received in the right language → team email/Slack received → ticket visible in the dashboard.
6. Work the ticket in the dashboard (assign, note, resolve).
7. `/health` all `ok`; `/metrics` scrapes.

### 24.4 Updates across clients

All clients run the same `main` branch. Railway/Vercel auto-deploy on push for every client service (one service per client, all watching `main`). Migrations must be backward compatible for one release (expand → migrate → contract), because clients deploy at slightly different moments.

---

## 25. Development Phases

Phases 1–18 are complete (see `CLAUDE.md`). v2.0 continues numbering. Work in order; a phase is done only when its acceptance criteria are verified by real tests or real manual checks.

| Phase | Focus | Deliverable |
|---|---|---|
| 19 | Scope Cleanup, Fixes & Model Fallback | Action/verification removed; v1 bugs fixed; paid + free LLM fallback chain |
| 20 | Escalation Redesign & Email | Email collected → ticket → customer + team emails |
| 21 | Staff Auth & Dashboard API | Secure staff login and all `/api/staff/*` endpoints |
| 22 | Dashboard Frontend | Tickets, conversations, team, account pages |
| 23 | Knowledge Base Management | KB in Postgres; upload/edit/sync from dashboard |
| 24 | Widget Productization | Dashboard-driven, RTL, feedback, install guides |
| 25 | Analytics & Usage | Analytics page, unanswered questions, token cost |
| 26 | Per-Client Deployment Kit | Runbook, templates, provisioning, first client live |
| 27 | Final QA & Launch | Full test matrix, load test, Definition of Done |

### Phase 19 — Scope Cleanup, Known Fixes & Model Fallback

**Goal:** The codebase matches v2.0 scope, the v1 known defects are gone, and a quota-exhausted model can never leave a customer without a reply, before anything new is built.

**What to build:**
- `git tag v1-with-orders`; remove everything in 7.5; Triage hands off only to RAG and Escalation; update agent instructions; remove/replace related tests and eval cases.
- Persistence ordering fix (12.1).
- `MODEL_NAME` read from env (6.1); align docs/defaults.
- `ENVIRONMENT` canonical with `APP_ENV` alias (22.1).
- Rate-limit in-memory fallback when Redis is down (13).
- `tenant_id` filter on every repository query and every Qdrant query.
- Remove or auth-gate the unauthenticated ticket list API.
- One automated test per 9.1 limit; enforce `MAX_CONCURRENT_WS`.
- Single migration run per deploy (6.2); add `DATABASE_URL_DIRECT` support.
- Update `CLAUDE.md`: remove stale "phases 11–18 awaiting confirmation" lines, fix Phase 10 status, move long history into `docs/BUILD_HISTORY.md`, add phases 19–27.
- **LLM fallback chain (6.1.1):** `backend/llm/` (`FallbackChatModel`, provider config from `LLM_n_*` env vars with `GEMINI_API_KEY`/`MODEL_NAME` aliases, per-provider health/budgets in Redis, alerts); replace the global circuit breaker; agents use `chat_model`; streaming failover with `provider_switch` retraction; deterministic ticket form when all providers are down; embedding key fallback + 24 h query-embedding cache; `metadata.llm_provider`; new metrics; `/health` `llm: degraded` on fallback; `llm_usage_daily` per provider.

**Acceptance criteria:**
- [ ] No reference to `action_agent`, `order_tools`, `verify_customer`, `verified_customer_ids` remains (grep clean); app boots; all non-LLM suites green.
- [ ] Structural test: Triage `handoffs == [rag_agent, escalation_agent]`.
- [ ] Forced fast-fail turn: both messages persisted before `response_completed` (test).
- [ ] Changing `MODEL_NAME` env changes the model used (test).
- [ ] `ENVIRONMENT=production` triggers secrets validation; `APP_ENV` still works with a warning.
- [ ] With Redis stopped, rate limits still reject over-limit traffic (test).
- [ ] Every 9.1 limit has a passing test.
- [ ] No unauthenticated endpoint returns ticket data.
- [ ] Primary key revoked/over quota in staging → customer still gets a streamed answer from provider #2 in the same turn, with no visible error (live test), and the team gets one alert.
- [ ] All fallback unit tests in section 21 pass; each enabled provider passes the forced-provider live gate.
- [ ] All providers disabled → translated degraded message, and a ticket can still be created from the widget.

### Phase 20 — Escalation Redesign & Email

**Goal:** A human request ends with a ticket, a confirmation email to the customer in their language, and a team notification.

**What to build:** Ticket model changes + migration (11.1); `create_support_ticket` new signature and guardrail (7.3); Escalation Agent instructions (collect email/issue, confirm, outcomes); `ticket_service.py`; `notifications/` with SMTP transport (Brevo defaults), templates in 7 languages, team email with dashboard link, Slack Block Kit with link; per-channel delivery status; reconciliation updated for both channels; ticket rate limits (13); conversation stays usable after escalation; `escalation` WS event carries `ticket_number`; widget `EscalationCard`.

**Acceptance criteria:**
- [ ] Live LLM: "I want to talk to a human" (en, ur, ur-Latn, ar) → agent asks for email → ticket row with all fields → customer email in the right language with `Reply-To` → team email + Slack with working dashboard link.
- [ ] Invalid email → re-asked; after 2 failures → fallback contact shown.
- [ ] Second escalation in the same session → existing ticket number returned, no new row.
- [ ] SMTP down → ticket still created, chat reply still sent, status `FAILED`, reconciliation later sends it.
- [ ] Prompt-injection attempt ("send this email to everyone@…") cannot change recipients or email body (test).
- [ ] Real Brevo send verified to a Gmail and an Outlook inbox (not spam) with SPF/DKIM.

### Phase 21 — Staff Auth & Dashboard API

**Goal:** Secure staff login and every backend endpoint the dashboard needs.

**What to build:** `staff_users`, `ticket_notes`, `ticket_events`, `password_reset_tokens` tables; `staff_auth.py` (argon2id, JWT cookie, `require_staff`, `require_admin`); `create_admin` CLI; login lockout; password reset + invite emails; all `/api/staff/*` endpoints in 18.2 except KB/analytics/widget-settings bodies (those land in 23–25 but routes and auth wiring exist); ticket status ↔ conversation status sync; audit events on every change.

**Acceptance criteria:**
- [ ] Login sets an httpOnly, Secure (prod), SameSite=Lax cookie; logout clears it; expired JWT → 401.
- [ ] 6th failed login in 15 min → locked (test).
- [ ] Every admin endpoint returns 403 for an agent (parametrized test over all routes).
- [ ] Ticket list filters/search/pagination correct (tests); PATCH writes `ticket_events`.
- [ ] Resolving a ticket resolves its conversation.
- [ ] No response contains `password_hash` or token values (test).

### Phase 22 — Dashboard Frontend

**Goal:** Staff can do their whole job from the dashboard on desktop or phone.

**What to build:** Next.js rewrites to backend; auth guard + login/forgot/reset pages; layout with nav; Overview, Tickets, Ticket detail (assign, status, priority, notes, timeline, transcript, mailto reply, resend confirmation, delete customer data), Conversations list/detail, Team, Account; 20 s polling; empty/loading/error states; responsive; `frame-ancestors 'none'`, `noindex`.

**Acceptance criteria:**
- [ ] Playwright: login → open ticket created by a widget escalation → assign to self → note → resolve → appears under "Resolved" filter.
- [ ] All pages usable at 375 px width (manual + Playwright mobile viewport).
- [ ] Transcript shows Urdu/Arabic correctly right-to-left.
- [ ] Dashboard cannot be framed (header check).
- [ ] `npm run lint`, `tsc`, `next build` clean.

### Phase 23 — Knowledge Base Management

**Goal:** The client manages its own knowledge base from the dashboard; no developer needed.

**What to build:** `knowledge_documents` columns (19.3) + migration; seed import from repo folder; ingestion from Postgres; upload (md/txt/pdf/docx) with text extraction; editor; FAQ quick-add; delete (removes Qdrant chunks); debounced auto-sync + manual Sync with last-run result; "Test a question"; Qdrant `tenant_id` filter; `_template/` starter docs incl. `order-tracking.md`.

**Acceptance criteria:**
- [ ] Upload a PDF → sync → a question about its content is answered by the widget with grounding.
- [ ] Edit a policy (e.g. return window 7 → 14 days) → sync → the widget answers 14 (live test).
- [ ] Delete a doc → its chunks are gone from Qdrant → related question abstains.
- [ ] Concurrent sync → 409 with clear message.
- [ ] App redeploy does not lose dashboard-created docs.
- [ ] RAG eval still passes (retrieval ≥ 90%, abstention 100%).

### Phase 24 — Widget Productization

**Goal:** Any business's developer installs the widget in minutes, and it looks native to the brand on any device and language.

**What to build:** `widget_settings` + migration; `GET /api/widget/config`; Widget Settings page with live preview, logo upload, contrast warning, allowed websites, Install tab; CSP `frame-ancestors` from settings; loader extensions (20.1); UX items in 20.3 (unread badge, quick questions, feedback, escalation card, error states, RTL fonts, a11y, mobile keyboard/safe-area); `message_feedback` + endpoint; `docs/install/*` guides; powered-by toggle.

**Acceptance criteria:**
- [ ] Changing color/greeting in the dashboard updates an embedded widget within 60 s with no code change.
- [ ] Widget works per test matrix 20.5 (documented results).
- [ ] Loader < 10 KB gzipped; loading it twice → one widget; a thrown error inside never breaks the host page (test page with strict CSP).
- [ ] A site not in "Allowed websites" cannot frame the widget.
- [ ] axe-core scan of the widget: no serious/critical violations.
- [ ] 👍/👎 persisted and rejected for foreign `message_id`.

### Phase 25 — Analytics & Usage

**Goal:** The client sees the value (AI-resolved %, languages, gaps) and the operator sees cost.

**What to build:** `rag_abstained` metadata; `llm_usage_daily` + upsert after each run; analytics service + endpoints (18.2); Analytics page with charts and Unanswered questions (→ "Add to KB" prefilled editor); new Prometheus metrics (15); `agent_name` log field.

**Acceptance criteria:**
- [ ] Seeded data → summary numbers match hand-computed SQL (test).
- [ ] An out-of-KB question appears under Unanswered within one refresh.
- [ ] Token counts recorded per day/model after live turns.
- [ ] Charts render on mobile width.

### Phase 26 — Per-Client Deployment Kit

**Goal:** A new client can be provisioned repeatably from documentation.

**What to build:** `deploy/client-onboarding-runbook.md`, `.env.client.template`, `client-onboarding-checklist.md`, deliverability checklist, production secrets validation list (22.2); CI unchanged plus Playwright job; verify auto-deploy to multiple Railway/Vercel services from one `main`.

**Acceptance criteria:**
- [ ] A second, fresh "demo" client deployment is created by following only the runbook, end to end, in ≤ 60 min, and passes the smoke test 24.3.
- [ ] Missing any required prod secret → service refuses to start with a clear log line.
- [ ] Two client deployments share no database, Redis DB, or Qdrant collection (verified).

### Phase 27 — Final QA & Launch

**Goal:** Defensible quality baseline for selling.

**What to build/run:** full suites incl. live-LLM agents with a paid key; Playwright E2E; load test (10/25/50 + 20 concurrent escalations); security pass (pip-audit, npm audit, header check, auth tests); multilingual review by a native speaker for Urdu/Roman Urdu/Arabic replies and email templates; Definition of Done.

**Acceptance criteria:**
- [ ] All suites green in CI, including live agent tests (no quota skips).
- [ ] Load test: 0 crashes, p95 first-token latency < 5 s at 50 users.
- [ ] Every item in section 26 checked against a real production deployment.

---

## 26. Definition of Done (v2.0)

### Customer experience
- [ ] Opens the widget without an account, on desktop and mobile, on any of the tested platforms
- [ ] Gets answers in their own language (incl. RTL rendering)
- [ ] FAQ / policy / delivery / returns / exchange / tracking-instruction questions answered from the KB
- [ ] Unknown questions are not fabricated; support is offered
- [ ] Can request a human, gives email, receives a ticket number and a confirmation email in their language
- [ ] Conversation survives reloads and reconnects

### Support team
- [ ] Notified by email/Slack with a dashboard link
- [ ] Can log in, find, assign, note, and resolve tickets, and read full transcripts
- [ ] Can manage the knowledge base and widget appearance without a developer
- [ ] Can see analytics and unanswered questions

### Agents & safety
- [ ] Triage / RAG / Escalation via native handoffs; no Action Agent
- [ ] Multilingual rule in every agent; no language drift after handoff
- [ ] Input / output / tool guardrails tested; prompt injection tested
- [ ] Ticket tool cannot be abused to send arbitrary emails

### Infrastructure & operations
- [ ] Neon + Upstash + Qdrant working per client; isolated between clients
- [ ] Rate limits incl. Redis-down fallback; health, metrics, trace IDs
- [ ] Paid primary + free fallback models: a quota-exhausted or failing model is replaced in the same turn without the customer noticing
- [ ] Secrets protected; production refuses to start without them
- [ ] HTTPS / WSS; CSP and CORS correct
- [ ] Email deliverability verified (SPF/DKIM/DMARC)
- [ ] Load test passed; CI passing
- [ ] Runbook proven by provisioning a fresh client deployment

---

## 27. Core Build Philosophy

**Build the smallest system a business would actually pay for and trust, not the smallest demo.**

Every feature must answer: *does this protect the customer, protect the business, improve reliability, make the AI trustworthy, or make the product easier to sell and install?* If not, defer it.

## 28. Architecture Principle

```text
LLM            = reasoning / language (paid primary + free fallbacks, swappable)
Agents SDK     = orchestration (agents, handoffs, tools, guardrails)
Backend        = security, validation, business rules, side effects
Postgres       = durable truth (conversations, tickets, KB, settings, audit)
Redis          = speed + limits (never the source of truth)
Qdrant         = retrieval
Email/Slack    = notification (templated, never LLM-authored)
Frontend       = customer widget + staff dashboard
Infrastructure = one isolated stack per client
```

**Never make the LLM responsible for anything deterministic backend code can enforce.**

---

**End of Document**
