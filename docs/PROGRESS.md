# PROGRESS — build status

> The only place status lives. Claude updates this at the end of every chunk and commits it with the code.
> Statuses: `todo` · `in-progress` · `done` · `blocked-external` · `⚠ external` (done, but a live-provider check could not run).
> Chunk definitions: `CLAUDE.md` §9. Spec: `Global_Multilingual_Live_Chat_Support_Agent.md` v2.0.

## Current
- **Phase:** 21 (Phase 19 PR #1 and Phase 20 PR #2 open, not merged)
- **Next chunk:** 21.2
- **Branch:** phase/21-staff-api

## Needs from user (external blockers)
- **Inbox check (20.8)** — two real Brevo sends were accepted on 2026-12-01 (attempt 1 each) to your `ESCALATION_EMAIL_TO`: `[TEST] [Support] We received your request (T-999998)` and `[TEST] [Support] New ticket T-999998 (normal)`. Please confirm inbox vs spam. `EMAIL_FROM_ADDRESS` is a @gmail.com address, which Brevo cannot DKIM-sign for that domain, so spam placement is likely until a client domain is used.
- **SPF/DKIM/DMARC** — deferred to per-client onboarding (Phase 26, deliverability checklist); not blocking.
- **Live LLM capacity** — Groq free tier (`LLM_2`, `openai/gpt-oss-120b`) allows 8,000 tokens/min and 200,000 tokens/day; one full live gate uses most of a day's budget (2026-12-02: TPD exhausted, `Retry-After` ~10 min rolling). A paid Gemini key (`LLM_1_API_KEY`) is still needed for the primary-provider gate and the staging "primary over quota → #2 answers + one alert" test; the dev Gemini key returns `503 high demand` / free-quota 429.
- **Neon migrations** — Neon is behind (no `llm_usage_daily`, no ticket v2 / staff tables). Per your instruction it is migrated only through a deploy checklist with a backup (Phase 26), never from a dev machine.
- **GitHub Actions secret `GEMINI_API_KEY`** — Add repository secret `GEMINI_API_KEY` (GitHub → Settings → Secrets and variables → Actions) so the live-LLM workflow can run. A free Gemini key is enough for CI. Unblocks: live part of 19.0 and every live-LLM gate.

## Baseline (filled in 19.1)
| Suite | Result | Command |
|---|---|---|
| unit + guardrails | 215 passed, coverage 93.6% (2026-11-27, incl. 8 new 19.0 tests) | `pytest backend/tests/unit/ backend/tests/guardrails/ -m "not live_llm" --cov --cov-fail-under=80` (no .env, local docker services, `GEMINI_API_KEY=""`) |
| integration | 30 passed, 1 deselected (live_llm) | `pytest backend/tests/integration/ -m "not live_llm"` |
| rag | 11 passed (after `python -m backend.rag.ingestion --mode full`: 14 chunks) | `pytest backend/tests/rag/` (local docker + dev Gemini key) |
| agents (live) | ⚠ external: 1 passed, 7 skipped, 7 failed — Gemini free tier `429 RESOURCE_EXHAUSTED` (20 requests/day) | `pytest backend/tests/agents/` |
| frontend lint/tsc/build | clean / clean / build OK | `npm run lint && npx tsc --noEmit && npm run build` |

## Phase 20 acceptance (spec §25) — evidence 2026-11-28, live re-run 2026-12-01/02 on Groq
| Criterion | Status | Evidence |
|---|---|---|
| Live: human request (en, ur, ur-Latn, ar) → email asked → ticket row → customer email in language with Reply-To → team email + Slack with dashboard link | ✅ live on Groq (en, ur, ar; ur-Latn see note) / ✅ deterministic parts | `LLM_FORCE_PROVIDER=2 LLM_2_MODEL=openai/gpt-oss-120b LLM_2_FLAGS=no_strict_schema pytest backend/tests/agents/test_escalation_live.py` (local Docker services, paced for Groq TPM): en ✅ ur ✅ (final run on final code), ar ✅ (previous run), ur-Latn ✅ in 3 earlier runs and via the resumed language retry (T-000218), then 1 miss (agent re-asked the optional name) → instruction fixed (D-023), live re-check ⚠ external (Groq TPD exhausted). Ticket fields `integration/test_ticket_service.py`; 7-language templates + Reply-To `test_notifications_email.py`; team email/Slack + link `test_team_notifications.py` |
| Invalid email → re-asked; after 2 failures → fallback contact | ✅ instructions + guardrail / ⚠ live | `test_escalation_flow.py` (result handling, "After 2 invalid attempts", SUPPORT_REPLY_TO); `test_support_tools.py` (TICKET_INVALID_EMAIL) |
| Second escalation in same session → existing number, no new row | ✅ | `integration/test_ticket_service.py::test_duplicate_escalation_returns_existing_ticket` |
| SMTP down → ticket created, chat reply sent, status FAILED, reconciliation sends later | ✅ | `integration/test_smtp_down_reconciliation.py` (tool returns `TICKET_CREATED`, both statuses FAILED, SMTP back → one pass delivers customer + team email, nothing left to retry) |
| Prompt injection cannot change recipients or bodies | ✅ | `test_support_tools.py` (schema has no recipient/body params; comma/CRLF `Bcc:` emails rejected; injected text keeps the validated recipient) |
| Real Brevo send to Gmail + Outlook (not spam) with SPF/DKIM | ✅ sent / ⏳ inbox check by user / SPF-DKIM-DMARC deferred to Phase 26 (not blocking) | `smtp-relay.brevo.com:587` STARTTLS, both accepted attempt 1 (2026-12-01): customer confirmation `[TEST] [Support] We received your request (T-999998)` and team `[TEST] [Support] New ticket T-999998 (normal)`, Reply-To set on both |

## Phase 19 acceptance (spec §25) — evidence 2026-11-28
| Criterion | Status | Evidence |
|---|---|---|
| No `action_agent`/`order_tools`/`verify_customer`/`verified_customer_ids`; app boots; non-LLM suites green | ✅ | grep over backend/evaluation/frontend src → 0 hits; `uvicorn backend.main:app` with no key → `/health` 503 `{postgres: ok, redis: ok, qdrant: ok, llm: down}`, 0 tracebacks; CI-equivalent unit+guardrails 372 passed 92.9%, integration 37 passed; ruff/format/pyright clean |
| Triage `handoffs == [rag_agent, escalation_agent]` | ✅ | `test_agent_structure.py` |
| Fast-fail turn: both rows persisted before `response_completed` | ✅ | `integration/test_persistence_ordering_db.py` |
| `MODEL_NAME` changes the model used | ✅ | `test_config_aliases.py::test_changing_model_name_changes_the_model_agents_use` |
| `ENVIRONMENT=production` → secrets validation; `APP_ENV` works with warning | ✅ | `test_config_aliases.py` |
| Redis stopped → rate limits still reject | ✅ | `test_rate_limit_fallback.py` |
| Every 9.1 limit has a passing test | ✅ | `test_input_limits.py`, `integration/test_conversation_limit_db.py` |
| No unauthenticated endpoint returns ticket data | ✅ | `test_input_limits.py` (`/tickets` 404, no ticket route registered) |
| Staging: primary over quota → streamed answer from #2 same turn, one alert | ⚠ external | fake-provider equivalents pass (`test_fallback_model.py`, `test_streaming_failover.py` end-to-end, `test_llm_alerts_and_usage_hooks.py`); live needs staging + second provider key |
| All fallback unit tests pass; each enabled provider passes the forced-provider gate | ✅ unit / ✅ provider 2 (Groq) with ⚠ external items / ⚠ external provider 1 | `LLM_FORCE_PROVIDER=2 pytest backend/tests/agents/ -m live_llm` (one test at a time, 40 s apart): routing 8/8 ✅; multilingual en/ur/ur_roman/ar/es ✅; escalation see Phase 20; handoff-drift ✅ 3/3 in a probe, then one empty model reply → fixed (empty-output retry/failover, D-023), live re-check ⚠ external (Groq TPD 200K exhausted 2026-12-02; quota now reported as skip via `all_providers_quota_limited`). First run found and fixed: handoff schema 400, reasoning replay, language-retry steering, retry restarting the turn (D-023). Provider 1 (Gemini) `503 high demand` ⚠ external |
| All providers disabled → translated degraded message; ticket still possible from widget | ✅ message / ⏳ 20.7 | `test_streaming_failover.py::test_degraded_message_is_in_the_customers_language` + stream test; widget fallback ticket form is chunk 20.7 |

## Chunks

| Chunk | Status | Commit | Verified by | Notes |
|---|---|---|---|---|
| 19.0 Make CI green + split (lazy LLM clients, live-llm.yml) | done | 83a660e | GitHub Actions on PR #1: `ci.yml` run 46145718187 success (security, lint, typecheck, test, frontend); `live-llm.yml` run 46145718244 success via skip notice "GEMINI_API_KEY not set, skipping live LLM checks"; import-without-key tests pass | live-llm real run still needs the repo secret |
| 19.1 Baseline & housekeeping | done | (this commit) | `git tag -n v1-with-orders` → 3cacce2; `wc -l docs/BUILD_HISTORY.md docs/archive/spec-v1.md`; baseline table above | v1 CLAUDE.md from 25b2636 → BUILD_HISTORY.md; spec v1.0 from e5827e6 → docs/archive/spec-v1.md; DECISIONS.md created in 19.0 |
| 19.2 Remove Action Agent + order tools | done | (this commit) | `ruff check`/`format --check`, `pyright backend/` 0 errors, CI-equivalent `pytest unit+guardrails -m "not live_llm" --cov` 178 passed 92.4%, integration 30 passed; grep `action_agent\|order_tools\|lookup_order_status\|check_refund_status` and `verify_customer\|verified_customer_ids\|VERIFICATION_` over backend/evaluation/frontend src → no hits; `test_agent_structure.py` asserts `triage.handoffs == [rag_agent, escalation_agent]` | Triage per spec §7.1 (order tracking → RAG); RAG never claims an order's status; see D-003 |
| 19.3 Remove verification system | done | (same commit as 19.2) | see 19.2 row | D-003; live routing eval `⚠ external` (free-tier quota) |
| 19.4 Persistence ordering fix | done (⚠ external live test) | (this commit) | `test_persistence_ordering.py` (unit, 8) + `integration/test_persistence_ordering_db.py` (real Postgres fast-failing turn: both rows committed before `response_completed`, which carries the assistant `message_id`); CI-equivalent unit+guardrails 186 passed 92.4%, integration 33 passed; pyright 0 errors | `test_full_conversation_flow_persists_to_postgres` is live_llm: ⚠ external (Gemini free-tier 429). D-004 |
| 19.5 Config fixes (ENVIRONMENT, MODEL_NAME, DATABASE_URL_DIRECT, single migration) | done | (this commit) | `test_config_aliases.py` (13: alias/override/warning/secrets/subprocess MODEL_NAME→agent model/direct URL/single migration); `DATABASE_URL=<bogus> DATABASE_URL_DIRECT=<local> alembic current` → `c823c17d759f (head)`; `grep 'alembic upgrade' Dockerfile Procfile railway.toml` → only railway.toml preDeployCommand; CI-equivalent unit+guardrails 199 passed 92.6%, integration 33 passed; pyright 0 | D-005 (Railway key is `preDeployCommand`), D-006 |
| 19.6 Rate-limit in-memory fallback | done | (this commit) | `test_rate_limit_fallback.py` (7, Redis forced down via failing client + fake clock: over-limit rejected for key/session/ip/global/WS cap, WARNING logged); CI-equivalent unit+guardrails 205 passed 92.8%, integration 33 passed; pyright 0 | D-007; per-customer scope removed per spec 13 |
| 19.7 tenant_id filters (SQL + Qdrant) | done | (this commit) | `test_repository_tenant_filter.py` runs all 17 repository functions on a recording session: every compiled WHERE contains `tenant_id`, inserts carry it, `session.get()` forbidden; Qdrant `query_points` + both deletes already filter `tenant_id` (retrieval.py:111, ingestion.py:150-170); CI-equivalent unit+guardrails 223 passed 92.8%, integration 33 passed | `db.get()` lookups replaced by tenant-filtered selects. Live `pytest backend/tests/rag/`: first run 7/11 (transient), rerun 11/11 passed |
| 19.8 Ticket API gating, §9.1 limit tests, MAX_CONCURRENT_WS | done | (this commit) | `test_input_limits.py` (13: one test per 9.1 row — 2,000 chars, 8 KB frame, 200/conversation, 50 history, attachments — plus 1013 close and `/tickets` 404 + no ticket route registered); `integration/test_conversation_limit_db.py` (201st message refused, conversation CLOSED); CI-equivalent unit+guardrails 237 passed 93.0%, integration 35 passed; pyright 0 | D-008 |
| 19.9 LLM provider config | done | (this commit) | `test_provider_config.py` (32: parsing/order/defaults, GEMINI_API_KEY+MODEL_NAME aliases, `.env` vs env precedence, 12 validation branches, prod refusal via `validate_required_secrets`, keys never in repr/errors, LLM_FORCE_PROVIDER allowed in dev / refused in prod / must name a configured provider); CI-equivalent unit+guardrails 267 passed 94.1%, integration 35 passed; pyright 0 | D-009; `.env.example` documents LLM_1..4 |
| 19.10 Provider health & budgets | done | (this commit) | `test_provider_health.py` (50 incl. both fake-Redis and Redis-down params, fake clock): classification of 11 error shapes; quota 15 min / daily 1 h / Retry-After / X-RateLimit-Reset; short 429 20 s; breaker 5-in-60 s → open 30 s → single half-open probe (success closes, failure reopens, stuck probe frees); 401/403 open 1 h + ERROR + alert; 404 open 1 h; 400 per-call skip; RPM/RPD budgets; v1 breaker gone. CI-equivalent unit+guardrails 312 passed 94.3%, integration 35 passed; pyright 0 | D-010 |
| 19.11 FallbackChatModel (non-streaming) + wiring | done (⚠ external live check) | (this commit) | `test_fallback_model.py` (17, fake providers): primary quota-429 → #2 answers in the same call; cooling provider skipped with zero requests; mixed-provider handoff turn via real `Runner.run` (Triage on #1, specialist step on #2); timeout quick retry; 5xx×2 failover; 400 per-call skip; RPM skip; keyless skip; all down → `DEGRADED_MESSAGE`; settings/tool shaping; tool-call ID normalization; every agent's model is the `FallbackChatModel` `chat_model`. CI-equivalent unit+guardrails 328 passed 92.9%, integration 35 passed; pyright 0 | D-011. Live call not run: dev Gemini key's free daily quota exhausted (429) |
| 19.12 Streaming failover + provider_switch UI | done | (this commit) | `test_streaming_failover.py` (7): failure before first delta → silent switch; mid-stream 503 → `llm.provider_switch` marker then fresh stream; TTFT timeout → silent switch; cooling provider not streamed; all fail → AllProvidersUnavailable; end-to-end `stream_turn` through the real SDK loop emits `response_retracted{provider_switch, ""}` then the replacement deltas; all down → degraded message. Frontend `npm run lint`, `npx tsc --noEmit`, `npm run build` clean. CI-equivalent unit+guardrails 335 passed 94.7%, integration 35 passed | D-012 |
| 19.13 Embedding key fallback + cache + KB_UNAVAILABLE | done (⚠ external, 1 live case) | (this commit) | `test_embedding_fallback.py` (11): paid 429 → free key on the same model; missing paid key → fallback; both fail → `EmbeddingUnavailableError` → `search()` raises → tool returns `KB_UNAVAILABLE`; cache hit (normalized query) avoids an API call, 24 h TTL, SHA-256 tenant-prefixed key; Redis outage doesn't block; RAG instructions offer a ticket; key config/aliases. CI-equivalent unit+guardrails 346 passed 94.7%, integration 35 passed; live `pytest backend/tests/rag/` 10/11 passed — first cold query timed out (10 s) on this machine: traced 168 s import, ~38 s client build, 16.7 s Gemini HTTP response | D-013 |
| 19.14a LLM provider metadata, metrics, /health llm | done | (this commit) | `test_llm_observability.py` (9): turn holder records the answering provider → `metadata.llm_provider/llm_model`; `llm_requests_total{provider,model,status}` and `llm_failover_total{from,to,reason}` increment on a quota failover; `/metrics` scrape shows both series; `/health` llm ok/degraded/down from provider states; read-only health check never claims the half-open probe. CI-equivalent unit+guardrails 355 passed 94.9%, integration 35 passed; pyright 0 | D-014 |
| 19.14b llm_usage_daily table + team alerts | done | (this commit) | migration round trip on local Postgres: `alembic upgrade head` → `downgrade -1` → `c823c17d759f` → `upgrade head` → `a1f3c9e2b7d4 (head)`; `integration/test_llm_usage_db.py` (upsert per provider/model/day: requests 3, failures 1, tokens summed; never raises); `test_llm_alerts_and_usage_hooks.py` (auth alert once/provider/hour, fallback alert after 5 min, primary resets timer, Redis + Redis-down; model fires usage/alert hooks with tokens); tenant inspection test covers the upsert. CI-equivalent unit+guardrails 367+ passed, integration 37 passed; pyright 0 | D-015 |
| 19.15 Phase 19 gate | done (⚠ external live items; PR blocked) | (this commit) | see "Phase 19 acceptance" below | degraded message translated (en/es/fr/ar/ur/hi; native review in 27.4); `.env.example` has EMBEDDING_* |
| 20.1 Ticket model changes + migration | done | (this commit) | local Postgres: `alembic upgrade head` → `downgrade -1` → `upgrade head` → `b7e2d4f1a9c3 (head)`; `integration/test_ticket_v2_migration.py` seeds v1 rows at `a1f3c9e2b7d4`, upgrades (number by creation order, email reference → `customer_email`, non-email dropped, `HIGH`→`high`, unknown→`normal`, `assigned_to` NULL, NULL→`PENDING`) and downgrades (v1 columns restored); `test_ticket_model.py`; CI-equivalent unit+guardrails 375 passed 93.0%, integration 38 passed; pyright 0 | D-016 |
| 20.2 ticket_service, duplicates, ticket limits | done | (this commit) | `integration/test_ticket_service.py` (7, real Postgres+Redis: create + conversation ESCALATED, duplicate returns existing, session 2/24 h, IP 5/h, email 3/24 h case-insensitive, rate-limited result carries latest number, no email in Redis keys); `test_ticket_service_unit.py` (8, fake session, Redis down: transaction order, duplicate skips limits, each limit); CI-equivalent unit+guardrails 387 passed 93.3%, integration 45 passed; pyright 0 | D-017 |
| 20.3 create_support_ticket tool + guardrail | done | (this commit) | `test_support_tools.py` (34: every result string, language allowlist, priority enum, length bounds, HTML/control stripping, guardrail rejects invalid/injected emails incl. comma lists and CRLF `Bcc:`, deliverability flag reaches email-validator, schema has no recipient/body params, injection text cannot change recipient); `guardrails/test_tool_guardrails.py` (5); handler passes client IP; CI-equivalent unit+guardrails 417 passed 93.8%, integration 45 passed; pyright 0 | D-018; new dep email-validator |
| 20.4 Escalation Agent instructions + WS ticket_number | done (⚠ external live) | (this commit) | `test_escalation_flow.py` (13: every result string handled, spec flow phrases, SUPPORT_REPLY_TO fallback, no WhatsApp in any agent, Triage/RAG triggers, `escalation` event carries `ticket_number` after `response_completed`, none while collecting email); integration: conversation stays ESCALATED on later turns; live `pytest backend/tests/agents/test_escalation_live.py` (en, ur, ur-Latn, ar) → 4 skipped: no provider available (dev Gemini key cooling after quota 429); CI-equivalent unit+guardrails 429 passed 93.8%, integration 46 passed | D-019 |
| 20.5 SMTP transport + customer templates (7 langs) | done | (this commit) | `test_notifications_email.py` (18): local aiosmtpd server with AUTH receives multipart mail with From/Reply-To and no header injection; unreachable server → 4 attempts with 2/4/8 s backoff; unconfigured → skipped; render for all 7 languages (number, business, escaped issue, `dir=rtl` for ar/ur only); `en` fallback; 500-char truncation; status SENT/FAILED recorded; end-to-end Arabic confirmation through fake SMTP. CI-equivalent unit+guardrails 448 passed 93.6%, integration 46 passed; pyright 0 | D-020; new dev dep aiosmtpd |
| 20.6 Team email + Slack + reconciliation | done | (this commit) | `test_team_notifications.py` (9): dashboard link + comma-separated recipients; team email fields, escaped customer text, Reply-To customer; Slack Block Kit with dashboard button; success → both SENT; partial failure → FAILED and reconciliation resends only Slack; total failure → one reconciliation pass resends both; unconfigured → NULL/FAILED; Slack retries via MockTransport; integration: per-channel status stored + picked up for retry; migration `c4d8e1f7a2b6` up/down/up on local Postgres. CI-equivalent unit+guardrails 451 passed 93.6%, integration 47 passed; pyright 0 | D-021 |
| 20.7 EscalationCard + fallback ticket form/endpoint | done | (this commit) | `test_fallback_ticket_endpoint.py` (17: token required / wrong-session token 401, created 201 + notifications scheduled, already_exists 200, rate-limited 429 + Retry-After, 422 invalid email / missing issue, safe 500, body bounds, dev-without-secret vs production, degraded reply flagged); `integration/test_fallback_ticket_db.py` (ticket on the session's conversation, fixed staff summary, ESCALATED); widget EscalationCard + FallbackTicketForm: `npm run lint`, `npx tsc --noEmit`, `npm run build` clean; CI-equivalent unit+guardrails 466 passed 93.4%, integration 48 passed | D-022 (route recorded) |
| 20.8 Phase 20 gate | done (⚠ external live items) | (this commit) | see "Phase 20 acceptance" below | reconciliation now also retries FAILED customer confirmations (one retry count per pass) |
| 20.9 Live gate on Groq + fixes found by it | done (⚠ external re-checks) | (this commit) | see the Phase 19/20 acceptance rows; unit: `test_fallback_model.py` (handoff shaping, reasoning stripped, empty output retry/failover), `test_streaming_failover.py` (no reasoning replay, empty stream retry/switch), `test_language_retry_reminder.py` (quote not code; resume from `run_data`), `test_escalation_flow.py` (optional name); CI-equivalent unit+guardrails 533+ passed 91.4%, integration 67 passed (2 alembic head checks belong to 21.1); ruff/format/pyright clean | D-023. Groq model `llama-3.3-70b-versatile` retired → `openai/gpt-oss-120b` (tool calls verified for gpt-oss-120b/20b and qwen3.8-27b). Gemini `tool_choice=required` check: 503; moot, the setting was removed |
| 21.1 Staff tables, staff_auth, create_admin | done | (this commit) | local Postgres `alembic upgrade head` → `downgrade -1` (→ `c4d8e1f7a2b6`) → `upgrade head` (→ `d5e9f2a3b8c1`), `alembic check` → no drift; `test_staff_auth.py` (31: argon2id hash/verify/rehash, 10-char min / 256 max, JWT round trip + TTL, expired / other secret / tampered / other tenant / wrong type / bad subject / alg none / no exp rejected, dev random secret, prod refuses unsigned, cookie HttpOnly+SameSite=Lax+Secure in prod, 401 no/invalid cookie, unknown/deactivated user 401, agent 403 on admin route, role from DB, CSRF header 403/ok, password change ends sessions); `test_create_admin.py` (7: argon2id, no `--password` arg, mismatch, short, invalid email, existing, DB down exit 2 without details); `integration/test_staff_users_db.py` (4: CLI creates active admin, case-insensitive duplicate refused, unique per tenant, `assigned_to` FK refuses non-staff and nulls on delete, notes/events SET NULL); tenant-filter test covers `staff_repository`; `test_secrets_validation.py` (STAFF_JWT_SECRET missing/short/equal to SESSION_SECRET refused in prod, value never in error); ruff/format/pyright clean | D-024; deps argon2-cffi, PyJWT |
| 21.2 Auth endpoints, lockout, reset, invite | todo | | | |
| 21.3 Ticket staff endpoints + audit + sync | todo | | | |
| 21.4 Conversation endpoints | todo | | | |
| 21.5 Users CRUD, llm/status, route stubs | todo | | | |
| 21.6 Phase 21 gate (role matrix, cookies, CSRF) | todo | | | |
| 22.1 Rewrites, api client, auth pages, layout | todo | | | |
| 22.2 Tickets list page | todo | | | |
| 22.3 Ticket detail page | todo | | | |
| 22.4 Conversations + Overview | todo | | | |
| 22.5 Team + Account | todo | | | |
| 22.6 Phase 22 gate (Playwright E2E) | todo | | | |
| 23.1 KB columns, seed import, ingest from DB | todo | | | |
| 23.2 Extraction + KB CRUD | todo | | | |
| 23.3 Auto-sync, sync endpoint, test-query | todo | | | |
| 23.4 _template starter docs | todo | | | |
| 23.5 Dashboard KB page | todo | | | |
| 23.6 Phase 23 gate | todo | | | |
| 24.1 widget_settings, public config, logo | todo | | | |
| 24.2 CSP frame-ancestors from settings | todo | | | |
| 24.3 Loader extensions (<10 KB) | todo | | | |
| 24.4 Widget UI from config | todo | | | |
| 24.5 RTL, dark mode, a11y, mobile | todo | | | |
| 24.6 Feedback 👍/👎 | todo | | | |
| 24.7 Widget Settings page + Install tab | todo | | | |
| 24.8 Install guides | todo | | | |
| 24.9 Phase 24 gate | todo | | | |
| 25.1 rag_abstained, agent_name, metrics | todo | | | |
| 25.2 Analytics service + endpoints | todo | | | |
| 25.3 Analytics page | todo | | | |
| 25.4 Phase 25 gate | todo | | | |
| 26.1 Client env template + secrets validation | todo | | | |
| 26.2 Runbook, checklists, README | todo | | | |
| 26.3 CI additions | todo | | | |
| 26.4 Demo client provisioning (user access needed) | todo | | | |
| 27.1 All suites incl. live agents | todo | | | |
| 27.2 Load test | todo | | | |
| 27.3 Security pass | todo | | | |
| 27.4 DoD report + native-speaker review | todo | | | |

## Session log
_One line per session: date · chunks completed · anything notable._
- 2026-12-01/02 · pushed phase/20, PR #2 (ci.yml green); live gate on Groq found 6 real issues (all fixed, D-023); real Brevo sends accepted; Groq daily token cap hit.
- 2026-11-28 · 20.1–20.8 on phase/20-escalation-email; live LLM still quota-blocked; real SMTP test send accepted.
- 2026-11-28 · pushed phase/19, opened PR #1, `ci.yml` green first run; no `LLM_2_*` in .env (names checked only) → live agent tests not re-run.
- 2026-11-27/28 · 19.0–19.15 (19.2+19.3 one commit; 19.14 split a/b) · no GitHub credentials here: nothing pushed, no PR, CI never ran on GitHub; live LLM checks blocked by exhausted free Gemini quota.
