# DECISIONS

> Why things are the way they are. One entry per decision: context · decision · consequences (3–6 lines).
> Numbered `D-NNN`, newest at the bottom.

## D-001 Lazy LLM/embedding clients and a lazy `chat_model` [19.0]
- **Context:** `backend/model_provider.py` and `backend/rag/embeddings.py` built `AsyncOpenAI(...)` at import time. With `GEMINI_API_KEY` empty (CI has no secrets) the openai SDK fell back to `OPENAI_API_KEY` and raised "Missing credentials", crashing every importer (CI step "Ingest knowledge base").
- **Decision:** cached factories `get_llm_client()` / `get_embedding_client()` (Gemini key + Gemini OpenAI-compatible `base_url`, traced httpx clients unchanged) raise `LLMConfigError("GEMINI_API_KEY is not set")` only when called. Agents use `chat_model`, a `LazyChatCompletionsModel` (Agents SDK `Model`) that builds its `OpenAIChatCompletionsModel` on the first request and delegates `get_response` / `stream_response` / `get_retry_advice`.
- **Consequences:** importing any backend module never needs a key; `validate_required_secrets()` still refuses production startup without one. `gemini_model` / `external_client` are gone; `chat_model` is the single model object (19.11 replaces its internals with `FallbackChatModel`). No new dependency.

## D-002 CI split: `ci.yml` (no secrets) + `live-llm.yml` (secret-gated) [19.0]
- **Context:** the single CI workflow mixed the PR gate with KB ingestion, RAG retrieval and live agent tests that need a Gemini key and free-tier quota.
- **Decision:** `ci.yml` runs lint, typecheck, test (migrations, unit+guardrail with ≥ 80% coverage, integration, all `-m "not live_llm"`), frontend (lint, `tsc --noEmit`, build) and security, with zero secrets. `live-llm.yml` exposes `secrets.GEMINI_API_KEY` as job env and guards every step with `if: env.GEMINI_API_KEY != ''`, printing a skip notice otherwise. Tests in `backend/tests/agents/` and `backend/tests/rag/` are auto-marked `live_llm` by a directory `conftest.py`; other live tests carry `@pytest.mark.live_llm` explicitly. Marker registered in `pyproject.toml`.
- **Consequences:** only `ci.yml` jobs should be required by branch protection. Both workflows also run on pushes to `phase/**` so phase branches get feedback before a PR exists.

## D-003 Chunks 19.2 and 19.3 committed together [19.2, 19.3]
- **Context:** the order tools were guarded by `authorize_order_access`, which is the verification system; `test_verification.py` imported `lookup_order_status`. Removing either alone leaves the suite red.
- **Decision:** one commit removes the Action Agent, order tools, and the whole verification system (incl. `auth/authorization.py`, whose only content was the mock order-owner map). Kept: the tool-guardrail framework (`validate_ticket_input`) and `mask_emails`; the PII-masking persistence test is renamed `test_pii_masking_persistence.py`. Routing eval's order cases became "track my order → RAG Agent" cases.
- **Consequences:** old conversations whose last agent was "Action Agent" resume on Triage (registry fallback). README still describes v1 scope; it is rewritten in 26.2.

## D-004 Persist-before-send implementation [19.4]
- **Context:** spec 12.1 requires the user row committed before `message_received`, and the assistant row before `response_completed` / terminal `error`. v1 persisted both after the stream ended.
- **Decision:** the WS receive loop calls `persist_user_message()` before acknowledging (persist failure → safe `error`, no ack, not enqueued); the queued item carries `persisted_id`. `stream_message()` holds back `response_completed` and `escalation` until `record_assistant_reply()` commits, then yields them with `message_id`. Turn history excludes the current user row and any later (still queued) user rows. Unhandled turn errors call best-effort `persist_error_reply()` before the `error` event (which carries `message_id` when the write succeeded).
- **Consequences:** a queued message's user row is stored at receipt, so stored order is arrival order (A, B, replyA, replyB). Response deltas still stream live; only terminal events wait for the commit.

## D-005 Railway `preDeployCommand`, not `releaseCommand` [19.5]
- **Context:** spec 6.2 says "Railway `releaseCommand` only". Railway's config-as-code has no `releaseCommand` key (docs list `preDeployCommand`), so the old `railway.toml` line was ignored, and `startCommand` overrides the Dockerfile `CMD` — production migrations effectively never ran from config.
- **Decision:** `railway.toml` runs `cd backend && alembic upgrade head` as `preDeployCommand` — the single production migration. Removed it from the Dockerfile `CMD` and the Procfile `release:` line. Local `docker compose` migrates via its own `command:` (dev only). Alembic uses `DATABASE_URL_DIRECT`, else `DATABASE_URL`.
- **Consequences:** spec intent (exactly one run per deploy) is met with Railway's real key. A unit test asserts exactly one non-comment `alembic upgrade` across Dockerfile/Procfile/railway.toml.

## D-006 Config names: ENVIRONMENT, MODEL_NAME, EMBEDDING_MODEL_NAME [19.5]
- **Context:** spec 22.1 makes `ENVIRONMENT` canonical (APP_ENV deprecated alias with a warning) and documents `MODEL_NAME` / `EMBEDDING_MODEL_NAME`; the code read `APP_ENV` / `GEMINI_MODEL_NAME` / `GEMINI_EMBEDDING_MODEL`.
- **Decision:** `Settings.environment` (+ `is_production`); `APP_ENV` is honoured only when `ENVIRONMENT` is unset and logs `config_deprecated_env_var`. `MODEL_NAME` and `EMBEDDING_MODEL_NAME` are read via pydantic `AliasChoices`, the old `GEMINI_*` names stay accepted. `populate_by_name=True` keeps field-name construction working in tests.
- **Consequences:** existing deployments keep working unchanged. `MODEL_NAME` becomes an alias for `LLM_1_MODEL` in 19.9.

## D-007 Rate-limit Redis-down fallback; per-customer scope removed [19.6]
- **Context:** spec 13 requires an in-memory per-process sliding window when Redis errors; v1 raised instead. Spec 13 also removes the per-authenticated-customer scope.
- **Decision:** every Redis call in `rate_limit_service` catches `RedisError`/`OSError`/`asyncio.TimeoutError`, logs `rate_limit_redis_unavailable` at WARNING and uses a per-key deque of timestamps (injectable `_now` clock); WS connection caps get an in-memory counter that `release` drains first. `check_authenticated_customer`, `get_retry_after` and `RATE_LIMIT_PER_AUTHENTICATED_CUSTOMER_PER_MINUTE` are removed (`retry_after` now comes from the same check).
- **Consequences:** limits are approximate while Redis is down (per process, N replicas ⇒ up to N× the limit). Fixed windows remain the Redis behaviour.

## D-008 Public ticket API removed; spec 9.1 limits in the WS handler [19.8]
- **Context:** `GET /tickets` and `/tickets/{id}` returned ticket data (incl. customer reference) with no authentication. Spec 9.1 limits were listed but none were enforced before the LLM.
- **Decision:** removed `backend/api/tickets.py` (staff ticket endpoints come in 21.3). Handler enforces: frame > 8 KB → `FRAME_TOO_LARGE`; attachment keys or non-text content → `ATTACHMENTS_NOT_SUPPORTED`; > 2,000 chars → `MESSAGE_TOO_LONG` (nothing stored in these cases). `persist_user_message` refuses the message once a conversation holds 200 messages, closes the conversation and the handler sends `CONVERSATION_LIMIT_REACHED` asking for a new conversation. History to the LLM is the 50 most recent messages. `MAX_CONCURRENT_WS` (default 1000, per process) → accept then close `1013`, so the code reaches the client.
- **Consequences:** error texts are English; the widget translates/handles codes in 24.4. Team notifications still link `/tickets/<id>` until 20.6 switches them to the dashboard URL.

## D-009 LLM provider config: raw `LLM_*` read in config.py, parsed in `backend/llm/provider_config.py` [19.9]
- **Context:** the number of providers varies per client (1–5 × 8 variables), which doesn't fit fixed pydantic fields, and only `config.py` may read the environment.
- **Decision:** `config.read_llm_env()` returns raw `LLM_*` + legacy alias variables (`.env`, then process env wins). `provider_config.parse_provider_chain()` builds an ordered, frozen `ProviderChain` (repr never shows keys); provider #1 defaults to Gemini and takes `GEMINI_API_KEY` / `MODEL_NAME` (as resolved by `Settings`) as aliases. FLAGS: `no_parallel_tools`, `no_strict_schema`, `no_temperature`, `max_output_tokens=<n>`, `temperature=<0..2>`; unknown flags are errors. Production: every error (incl. `LLM_FORCE_PROVIDER` set, missing #1 key) fails `validate_required_secrets`. Dev/test: invalid optional providers are dropped with a WARNING; a missing #1 key is tolerated.
- **Consequences:** `python-dotenv` (already a dependency) is now used directly. 19.11 builds one `OpenAIChatCompletionsModel` per `ProviderChain.active` entry.

## D-010 Provider health details [19.10]
- **Context:** spec 6.1.1 lists the rules but not storage shape, daily-quota timing details, or 404 handling.
- **Decision:** one JSON record per provider in Redis (`{tenant}:llm:health:{n}:{name}`, 2-day TTL; written to memory too, read from memory when Redis errors). Wall clock (`time.time`, injectable) because state is shared across processes. Daily-quota 429s (message mentions per-day/daily) without reset headers cool for 1 h, i.e. "re-probed hourly", instead of computing each provider's midnight; other quota 429s cool 15 min. 404 (model not found, G12) → open 1 h + alert. 413/422 are treated like 400 (skip for this call). A half-open probe that never reports back frees the slot after 30 s. RPM/RPD budgets are Redis counters per minute / per UTC day.
- **Consequences:** v1's global breaker and `record_llm_*` calls are removed; the runner has no fail-fast until 19.11 wires `FallbackChatModel` (which consults this module and returns the degraded message when no provider is available).

## D-011 FallbackChatModel wiring choices [19.11]
- **Context:** spec 6.1.1 defines failover behaviour; the SDK's runner-level retry policy (v1 `DEFAULT_RUN_CONFIG`) would re-run the whole chain on errors.
- **Decision:** `chat_model = FallbackChatModel()` (models built per provider on first use, from `load_provider_chain().active`). The SDK retry policy is removed; the model does one 300 ms retry on timeout/5xx, instant failover on 429/401/403/404, per-call skip on 400. Non-provider exceptions propagate (bugs aren't masked). A provider with an empty key is skipped. `AllProvidersUnavailable` → runner returns `DEGRADED_MESSAGE` with `block_reason="llm_unavailable"`. `previous_response_id`/`conversation_id` are never forwarded (Chat Completions only). Tool-call IDs not matching `^[A-Za-z0-9_-]{1,40}$` are replaced by `call_<hex>`. `stream_response` already switches silently before the first event; mid-stream switching is 19.12.
- **Consequences:** `LazyChatCompletionsModel` is gone. `get_llm_client()` remains for the `/health` probe until 19.14 reports per-provider health.

## D-012 Streaming failover signalling [19.12]
- **Context:** spec 6.1.1 requires a silent switch before the first delta and a `provider_switch` retraction mid-stream; the model layer can only yield Responses-format stream events.
- **Decision:** `FallbackChatModel.stream_response` yields a `ProviderSwitchEvent` marker (type `llm.provider_switch`) when a provider fails after a text delta was sent, then replays the step on the next provider; the SDK forwards unknown events as `RawResponsesStreamEvent`, and `stream_turn` converts the marker to `response_retracted{reason:"provider_switch", replacement:""}`. "Before first token" = before the first `response.output_text.delta`. Time-to-first-token limits (8 s primary / 10 s fallbacks) apply per event gap until the first delta; a timeout counts as a transient failure. The widget drops the partial message and shows "Typing…".
- **Consequences:** no quick retry while streaming (switching is faster). Provider #1's partial `response.created` events are harmless: the SDK builds the step from the final `response.completed`.

## D-013 Embedding key fallback, query cache, KB_UNAVAILABLE [19.13]
- **Context:** spec 6.1.1 / 7.2 / 22.1: same-model key fallback, 24 h query cache, `KB_UNAVAILABLE` tool result.
- **Decision:** `EMBEDDING_API_KEY` (default = provider-#1 key; `LLM_1_API_KEY` is now an alias of `GEMINI_API_KEY` in `Settings`) then `EMBEDDING_FALLBACK_API_KEY`, both on `EMBEDDING_MODEL_NAME`. Cache key `{tenant}:embcache:` + SHA-256 of `model + "\n" + lowercased, whitespace-collapsed query` (model included so a model change can never serve stale vectors); Redis errors skip the cache. Retrieval embeds once before the Qdrant retry loop with a 10 s limit covering both keys (v1 allowed 5 s for embedding + Qdrant together); failure → `KnowledgeBaseUnavailableError` → tool returns `KB_UNAVAILABLE` (renamed from `KNOWLEDGE_BASE_TEMPORARILY_UNAVAILABLE`); RAG Agent offers a ticket.
- **Consequences:** a cold first query on a very slow host can exceed 10 s (seen locally on /mnt/c: ~38 s client build + 16.7 s response); revisit only if seen in production logs (`Query embedding unavailable: TimeoutError`).

## D-014 Carrying the answering provider to persistence; /health llm without a network call [19.14a]
- **Context:** `FallbackChatModel` doesn't receive the run context, and the SDK runs streamed turns in a child task.
- **Decision:** the runner sets `current_turn_llm` (ContextVar) to a fresh mutable `TurnLLMUsage` at the start of each turn; the child task copies the context but shares the holder, so the model's writes reach `record_assistant_reply`, which adds `llm_provider`/`llm_model` to message metadata (last provider that answered in the turn). Metrics are counted in the model (`status` = `success` or the failure kind; failover `reason` = failure kind or `unavailable` when skipped). `/health` llm is computed from shared provider-health state: first keyed provider healthy → `ok`, only a later one → `degraded`, none → `down` — no LLM request, no quota.
- **Consequences:** `get_llm_client()` is no longer used by `/health`. 19.14 split into 19.14a/19.14b.

## D-015 Usage table and provider alerts [19.14b]
- **Context:** spec 6.1.1 / 11.1 / 15 require per-provider daily usage and a team alert (max 1/provider/hour) after 5 min on a fallback or on 401/403; spec 20.5/20.6 (templated async SMTP) isn't built yet.
- **Decision:** `llm_usage_daily` (tenant, UTC day, provider, model, requests, failures, input/output tokens; unique key) upserted atomically with `INSERT … ON CONFLICT DO UPDATE` after every model call. `FallbackChatModel` fires usage + alert work as background tasks through one `_spawn` hook (never delays/breaks a turn; unit tests stub it). `llm_alert_service` dedupes with Redis `SET NX EX 3600` (memory fallback), tracks `fallback_since` per primary, also alerts on 404 model-not-found (G12). Alert texts are fixed templates naming providers only; delivery reuses `SLACK_WEBHOOK_URL` and the SMTP settings (sync smtplib in a thread, like v1) — 20.5 moves it to the async templated transport.
- **Consequences:** migration `a1f3c9e2b7d4` is additive (new table); its downgrade drops the table (documented as destructive).

## D-016 Ticket v2 migration as an expand step [20.1]
- **Context:** spec 11.1 makes `customer_email` required and replaces `customer_reference`; §5 rule 16 requires one-release backward compatibility; v1 rows have no email and `assigned_to` is free text.
- **Decision:** `customer_email` (and `issue_description`) stay nullable in the DB; the ticket service (20.2/20.3) enforces "required". `number` comes from `ticket_number_seq` (existing rows numbered by `created_at`); displayed `T-000142`. `priority` → enum (unknown → `normal`), `assigned_to` → nullable UUID (v1 text discarded; FK in 21.1), `notification_status` → `team_notification_status` enum `delivery_status` (NULL → `PENDING`). Legacy `ticket_id` (`TCK-…`) is kept until 20.3 moves the code to `number`. Data deletion now nulls email/name/issue.
- **Consequences:** destructive steps (dropping `customer_reference`, discarding v1 `assigned_to`) are documented in the migration docstring; downgrade restores the v1 columns (values approximate).

## D-017 Ticket service order of checks [20.2]
- **Context:** spec 7.3/13 list duplicate detection and three abuse limits but not their order or what a rate-limited customer is told.
- **Decision:** duplicate check first (an open/assigned/in-progress ticket on the conversation is returned without counting limits), then session (2/24 h), email (3/24 h, keyed by SHA-256 of the lowercased email so no address is stored in Redis), IP (5/h) via `rate_limit_service` (in-memory fallback when Redis is down). A rate-limited result carries the conversation's latest ticket so the agent can quote its number. Insert + `created` event hook + conversation `ESCALATED` run in one transaction; the `ticket_events` write is a hook filled in by 21.1.
- **Consequences:** an attempt that trips a later limit still consumes earlier counters (approximate, safe side).

## D-018 create_support_ticket validation split; email-validator dependency [20.3]
- **Context:** spec 7.3 puts validation in the tool guardrail, but SDK tool guardrails can only allow/reject, not rewrite arguments.
- **Decision:** the async tool input guardrail rejects with the structured results `TICKET_INVALID_EMAIL` (syntax + domain deliverability via DNS, off the event loop; `EMAIL_CHECK_DELIVERABILITY`, default on) and `TICKET_MISSING_ISSUE`. The tool body normalizes via `guardrails/ticket_input.py` (language allowlist → else `en`, priority enum → else `normal`, HTML/control-char stripping, length bounds 2,000/600/100 by truncation) and returns `TICKET_CREATED: T-…`, `TICKET_ALREADY_EXISTS: T-…`, `TICKET_RATE_LIMITED[: T-…]`, `TICKET_ERROR`. `notify_human_team` is no longer an LLM tool: notifications are scheduled by the backend after commit. The WS client IP now reaches `SupportContext` for the per-IP limit.
- **Consequences:** new dependency `email-validator` (spec-named; brings `dnspython`). Emails with spaces, commas or CR/LF are rejected before parsing, so the tool can't be used for header injection or extra recipients.

## D-019 When a conversation is ESCALATED and when the `escalation` event fires [20.4]
- **Context:** v1 marked a conversation ESCALATED (and sent `escalation`) whenever the Escalation Agent answered, even while still asking for the email; spec 7.3 step 8 / 12 tie escalation to the ticket and its number.
- **Decision:** only `ticket_service` sets ESCALATED (on ticket creation); `update_conversation` never downgrades ESCALATED to WAITING_FOR_USER, so later FAQ turns keep it. The runner sends `escalation {agent, ticket_number}` after `response_completed` only when `create_support_ticket` set `context.escalation_ticket_number` in this turn (created or already existing). The 2-invalid-emails fallback contact is `SUPPORT_REPLY_TO` (new env var), or "the contact details on the business's website" when unset; it is baked into the instructions at import.
- **Consequences:** `escalations_total{reason="ticket"}` now counts turns that produced/found a ticket.

## D-020 SMTP transport without a new runtime dependency; aiosmtpd for tests [20.5]
- **Context:** spec 17.1 requires async, non-blocking SMTP with retries; no library is named. CLAUDE.md §8 names aiosmtpd for fake SMTP servers.
- **Decision:** `backend/notifications/email.py` uses stdlib `smtplib` in `asyncio.to_thread` (10 s timeout, STARTTLS when offered — required on 587, 1 + 3 retries after 2/4/8 s), returning a bool and never raising or logging addresses/bodies. Templates are JSON (`subject`, `body_text`, `body_html`) rendered with `str.format`; every value is HTML-escaped for the HTML part, newlines in the subject are flattened, RTL (`dir="rtl"`) for `ar`/`ur` (not `ur-Latn`). The customer confirmation goes only to the ticket's validated email with `Reply-To: SUPPORT_REPLY_TO`, and records `customer_email_status` SENT/FAILED (SMTP not configured → FAILED, so staff can see it and resend in 21.3). New dev dependency: `aiosmtpd`. New env: `BUSINESS_NAME`, `DASHBOARD_URL`, `EMAIL_FROM_ADDRESS`, `EMAIL_FROM_NAME`; `SMTP_HOST` defaults to Brevo.
- **Consequences:** template translations (ur, ur-Latn, ar, hi, es, fr) need the native-speaker review in 27.4.

## D-021 Per-channel team notification status [20.6]
- **Context:** spec 17.3 asks for per-channel status and reconciliation; v1 had one status and resent every channel.
- **Decision:** new columns `team_email_status` / `team_slack_status` (NULL = not configured). `notify_team` attempts only configured channels not yet SENT; overall `team_notification_status` is SENT when every configured channel delivered, else FAILED (+1 retry count; reconciliation retries up to 3). No configured channel ⇒ FAILED (visible to staff). Team email: fixed English template to every `ESCALATION_EMAIL_TO` address, `Reply-To` = customer email so staff can answer from their mail client; Slack: Block Kit with an "Open in dashboard" button; both link `${DASHBOARD_URL}/dashboard/tickets/<uuid>`. The v1 senders/`notify_human_team`/legacy `create_ticket` in `escalation_service` are removed; it now only schedules the two background sends.
- **Consequences:** staff-language team templates (STAFF_LANGUAGE) can be added later as other `<lang>.json` files.

## D-022 Fallback ticket endpoint and widget signals [20.7]
- **Context:** spec 6.1.1 / 20.3 name a deterministic ticket form for when all LLM providers are down, but not its route or how the widget learns the state.
- **Decision:** `POST /api/widget/fallback-ticket` with body `{session_id, email, issue, language}` and `Authorization: Bearer <session token>` (validated against `session_id`; like the WebSocket, skipped only in non-production when `SESSION_SECRET` is empty — G5). Same validation (`ticket_input`), limits and emails as the tool via `ticket_service.create_from_fallback_form`; `summary_for_staff = "Submitted via fallback form (AI unavailable)"`, `reason = "fallback_form"`. Responses: 201 created / 200 already_exists with `ticket_number`; 401 / 422 (`TICKET_INVALID_EMAIL`, `TICKET_MISSING_ISSUE`) / 429 (`Retry-After: 3600`, existing number) / 500, all in the `{error: {code, message}}` shape. The degraded reply's `response_completed` carries `degraded: true`, which shows the form. The `escalation` event carries `ticket_number` and the customer's own `email` (shown only to that customer) for the EscalationCard; the widget now attaches it to the last finished assistant message because it arrives after `response_completed`.
- **Consequences:** widget strings are English until 24.4 localizes the UI.
