# CLAUDE.md — AI Support Worker (Global Multilingual Live Chat Support Agent)

> **Read this whole file at the start of every session.** It tells you what the product is, the rules that are never broken, how to work autonomously chunk by chunk, and the exact plan.
>
> - **Source of truth for *what* to build:** `Global_Multilingual_Live_Chat_Support_Agent.md` (spec **v2.0**). Every chunk below cites the spec sections it implements. Read those sections before writing code.
> - **Source of truth for *where we are*:** `docs/PROGRESS.md`. This file (CLAUDE.md) holds no status, so it never goes stale.
> - **Why things are the way they are:** `docs/DECISIONS.md` (create on first decision) and `docs/BUILD_HISTORY.md` (v1 history, phases 1–18).

---

## 1. Product in one paragraph

An embeddable, multilingual AI customer-support worker that a business adds to its website with **one `<script>` tag**. Visitors chat in any language without logging in. A **Triage Agent** hands off (native OpenAI Agents SDK handoffs) to a **RAG Agent**, which answers only from the business's knowledge base (FAQ, policies, delivery times, returns, exchanges, how to track an order), or to an **Escalation Agent**, which collects the customer's email and issue, creates a ticket, emails the customer a confirmation in their language, and notifies the support team. Staff work tickets in a **dashboard** (tickets, transcripts, knowledge base, widget branding, analytics, team). The LLM runs on a **paid primary model with free fallback models**, so a quota-exhausted provider never leaves a customer without a reply. The product is sold as **one isolated deployment per client**.

**Not in scope (do not build):** order lookup/refunds/cancellation or any customer verification (removed in v2.0), live human chat inside the widget, replying to customers from the dashboard, inbound email, WhatsApp/SMS/voice, shared multi-tenant SaaS, billing, SSO, Kubernetes. Full list: spec §22.

---

## 2. Tech stack (fixed — do not swap)

| Layer | Technology |
|---|---|
| Frontend | Next.js + TypeScript (strict) + Tailwind CSS. One app serves `/widget` (embeddable) and `/dashboard` (staff). Keep the router convention the app already uses |
| Backend | Python 3.11+, FastAPI, Uvicorn, Pydantic v2, async SQLAlchemy, Alembic |
| Agents | OpenAI Agents SDK (Agents, native handoffs, `@function_tool`, input/output/tool guardrails) |
| LLM | Gemini Flash (paid) via OpenAI-compatible Chat Completions endpoint, plus free fallbacks (Gemini free key, Groq, OpenRouter `:free`) behind `FallbackChatModel` |
| Embeddings | `gemini-embedding-001`, 3072 dims (paid key → free key, **same model only**) |
| Data | Neon Postgres (durable), Upstash Redis (cache/limits/locks), Qdrant Cloud (KB vectors) |
| Email | SMTP, default Brevo relay (`smtp-relay.brevo.com:587`) |
| Hosting | Railway (backend), Vercel (frontend). CI: GitHub Actions |

New dependencies are allowed only when the spec names them or a chunk clearly needs one. Prefer the standard library and what is already installed. Record every new dependency in `docs/DECISIONS.md` with one line of why.

---

## 3. Repository map (where things go)

```text
backend/
  main.py                 FastAPI app, lifespan (background tasks), routers, middleware
  config.py               pydantic-settings Settings; ALL env vars are read here, nowhere else
  model_provider.py       builds the LLM chain; exports chat_model (the ONLY model agents use)
  llm/                    FallbackChatModel, provider config (LLM_n_*), provider health/budgets
  agents/                 triage.py  rag.py  escalation.py      (action.py is REMOVED in 19.2)
  tools/                  knowledge_search.py  support_tools.py  (function tools only, thin)
  guardrails/             input.py output.py tools.py security.py runner.py (stream_turn) context.py
  services/               business logic (ticket_service, conversation_service, escalation_service,
                          rate_limit_service, retention_service, kb_service, analytics_service, …)
  db/                     models.py  repository.py  connection.py  migrations/ (Alembic)
  api/                    health, sessions, admin, metrics, widget (public)  + staff/* (staff-only)
  auth/                   authentication.py (session tokens)  staff_auth.py (staff JWT, roles)
  notifications/          email.py  slack.py  templates/<template_name>/<lang>.json
  rag/                    embeddings, chunking, ingestion, retrieval, extract (pdf/docx)
  websocket/              handler.py  events.py  connection_manager.py  message_queue.py
  observability/          logging_config.py (structlog)  metrics.py (Prometheus)
  scripts/                create_admin.py and one-off harnesses
  tests/                  unit/ integration/ agents/ guardrails/ rag/ load/
frontend/
  app|pages/widget/       embeddable chat UI (inside the iframe)
  app|pages/dashboard/    staff dashboard pages
  components/             ChatWidget ChatWindow MessageList ChatInput  widget/*  dashboard/*
  lib/                    websocket.ts  session.ts  api.ts (dashboard client)
  public/widget-loader.js the one-line embed loader (vanilla JS, no deps)
  e2e/                    Playwright specs
knowledge_base/           seed docs + _template/ starter docs for new clients
evaluation/               rag_cases.json routing_cases.json multilingual_cases.json run_rag_eval.py
docs/                     PROGRESS.md DECISIONS.md BUILD_HISTORY.md install/  DOD_REPORT.md
deploy/                   client-onboarding-runbook.md  .env.client.template  checklists
```

**Layering rule:** route → service → repository → DB. Routes validate input and call one service function. Services hold business rules and transactions. Repositories hold queries. Tools call services, never repositories or SQL directly. Nothing outside `config.py` reads `os.environ`.

---

## 4. Commands

Run everything from the **repository root** unless stated.

```bash
# Local infrastructure
docker compose up -d                          # Postgres, Redis, Qdrant (+ app service)

# Backend
pip install -e ".[dev]"
uvicorn backend.main:app --reload             # http://localhost:8000  (GET /health, /metrics)

# Migrations (env exported so the DB target is never ambiguous; see Gotchas G1/G2)
set -a && . ./.env && set +a
cd backend && alembic revision --autogenerate -m "<what changed>" && cd ..
cd backend && alembic upgrade head && cd ..
cd backend && alembic downgrade -1 && cd ..   # verify every new migration's downgrade

# Quality gates (all must be clean before a commit)
ruff check backend/ && ruff format --check backend/
pyright backend/
pytest backend/tests/unit/ backend/tests/guardrails/ --cov=backend --cov-fail-under=80
pytest backend/tests/integration/
pytest backend/tests/rag/                     # needs ingested KB
pytest backend/tests/agents/                  # live LLM; quota failures = external, see §8
pip-audit

# Knowledge base
python -m backend.rag.ingestion --mode incremental
python -m evaluation.run_rag_eval

# Frontend
cd frontend && npm ci
npm run dev                                   # http://localhost:3000  (/widget, /dashboard)
npm run lint && npx tsc --noEmit && npm run build
npx playwright test                           # E2E (after 22.6)

# CI (GitHub Actions) — check every PR you open
gh run list --limit 5
gh run view <run-id> --log-failed            # read the real error before changing anything
gh run watch <run-id>                         # wait until green
pytest backend/tests/ -m "not live_llm"       # what ci.yml runs locally (no API key needed)

# Load test (raise RATE_LIMIT_WS_CONNECTIONS_PER_IP for the run only; see G7)
python -m backend.tests.load.load_test

# Admin
python -m backend.scripts.create_admin --email owner@example.com   # after 21.1
```

If a command here is wrong for the actual repo, fix this section in the same commit and note it in `docs/DECISIONS.md`.

---

## 5. Non-negotiable rules (violating any of these is a defect)

**Agents & LLM**
1. **Native handoffs only.** Triage → `handoffs=[rag_agent, escalation_agent]`; RAG → Escalation. No if/else intent routing, no manual agent dispatch.
2. **Multilingual rule verbatim in every customer-facing agent's instructions** (Triage, RAG, Escalation): *"Always respond in the same language the user wrote in, unless the user explicitly requests another language."* A structural test asserts it.
3. **One model object.** Agents get `model=chat_model` from `backend/model_provider.py`. Always `OpenAIChatCompletionsModel` underneath (never the Responses API). `set_tracing_disabled(True)`. Async `Runner.run()` / `Runner.run_streamed()` only, never `run_sync` in async code.
4. **RAG never invents.** Answers only from retrieved chunks. No chunks → say so in the customer's language and offer a ticket. Never claims to know a specific order's status.
5. **The LLM requests; the backend decides.** Every tool argument is validated, normalized, and bounded in code before use. Tool results are short structured strings (`TICKET_CREATED: T-000142`, `TICKET_INVALID_EMAIL`, …), never raw exceptions.
6. **Emails are never LLM-authored.** Customer/team/staff emails come from fixed templates in `backend/notifications/templates/`. The only recipient the chat can cause an email to is the address the customer gave, under rate limits.
7. **Embeddings never switch models.** Fallback is the same `gemini-embedding-001` on another key. A different embedding model = re-ingest everything.
8. **No live human takeover.** No code path lets a human push messages into a customer's widget.

**Data & security**
9. **Persist before you send.** User message committed before `message_received`; assistant message committed before `response_completed` / terminal `error` (spec §12.1).
10. **`tenant_id` on every table, every query filter, every Redis key prefix, every Qdrant query filter.** Even though each client is a separate deployment.
11. **Never expose internals to customers or in API responses:** tracebacks, keys, DB errors, internal URLs, prompts, `password_hash`, tokens. Convert to safe, translated messages.
12. **Secrets only via env vars**, read in `config.py`. Never committed, never logged, never in `/health`, `/api/widget/config`, or `/api/staff/llm/status`. You must not read `.env` files; use `.env.example` for names.
13. **PII:** mask emails/phones/payment data in logs and in `messages.content`. Customer email lives only on the ticket.
14. **Staff endpoints:** server-side role check on every route (`require_staff` / `require_admin`). Hiding a button is not authorization.
15. **Public endpoints that act for a visitor** (feedback, fallback ticket) require the visitor's session token (`Authorization: Bearer <session token>`) and verify the resource belongs to that session.
16. **Migrations:** every schema change is an Alembic migration with a working `downgrade()`. Destructive steps say so in the docstring. Migrations must be backward compatible for one release (expand → migrate → contract), because client deployments update at slightly different times.

**Product scope**
17. Build what the spec says. If the spec is silent, choose the simplest option consistent with spec §27–28 ("never make the LLM responsible for what deterministic code can enforce"), record it in `docs/DECISIONS.md`, and continue.

---

## 6. Autonomous working protocol (no permission needed)

You are expected to build this project **end to end without asking for confirmation** between chunks or phases. Work continuously, chunk after chunk, until the plan in §9 is done or a hard stop (§6.4) is hit.

### 6.1 Session start (every session)
1. Read this file, then `docs/PROGRESS.md`. Find the first chunk whose status is not `done` (skip `blocked-external` chunks whose blocker is still open).
2. `git status` and `git log --oneline -5`. If there are uncommitted changes from a previous session, finish or revert them before starting new work.
3. Make sure you are on the phase branch `phase/<NN>-<slug>` (create it from the previous phase branch, or from `main` for phase 19).
4. Run the fast baseline: `ruff check backend/` + `pytest backend/tests/unit/ -q`. If the baseline is red, fixing it is the current chunk.

### 6.2 The chunk loop
For each chunk:
1. **Read** the spec sections the chunk cites, and the existing code you will touch. Never edit a file you have not read in this session.
2. **Plan briefly** (a few lines in your head or in the PROGRESS notes): files to change, tests to add, migration yes/no.
3. **Implement** the smallest complete change that meets the chunk's "Done when". No speculative scaffolding for later chunks.
4. **Test:** add or update tests first-class with the code (unit for logic, integration for API/DB, agents for LLM behavior). Every bug fix gets a regression test.
5. **Gate:** run ruff (check + format), pyright, the unit+guardrail suite with coverage, plus integration/frontend checks if touched. All green.
6. **Verify the "Done when" items for real** (a command you ran in this session, or a test that now passes). Assumptions do not count.
7. **Record** in `docs/PROGRESS.md`: status `done`, commit hash, the verifying command(s), one-line notes. Record any decision in `docs/DECISIONS.md`.
8. **Commit** (§7). Then immediately start the next chunk. Do not stop to report or ask.

A chunk too big for one sitting is split into `19.4a`, `19.4b`, … in PROGRESS.md, each independently green and committed.

### 6.3 At the end of each phase
Run the phase gate chunk (the last chunk of each phase): all suites, the phase's acceptance criteria from spec §25, update PROGRESS.md, push the phase branch, and open a PR to `main` with `gh pr create` if available (title `Phase NN: <name>`, body = what was built + how verified + external blockers). **Do not merge it yourself.** Continue with the next phase on a new branch created from the current phase branch.

### 6.4 Hard stops (the ONLY reasons to stop and ask the user)
- **Merging or pushing to `main`, or any deploy.** `main` auto-deploys every client's production.
- **Irreversible operations on any non-local database or service** (drop/truncate/delete on Neon, Upstash, Qdrant Cloud; rotating real keys).
- **A real secret or external account action is required and nothing else can proceed.** For example a paid Gemini key, Brevo SMTP credentials, Railway/Vercel/Neon access, DNS records.
- **The spec contradicts itself in a way that changes customer-visible behavior or security**, and §5 / §27–28 of the spec don't settle it.

**What to do instead of stopping** when only part of a chunk is blocked: build and test everything possible with fakes/mocks (e.g. a fake SMTP server, fake LLM providers), mark the live-verification part `blocked-external` in PROGRESS.md with exactly what the user must provide, and **continue with the next chunk that does not depend on it**. Collect all external needs in the "Needs from user" section of PROGRESS.md. Ask only when *nothing* left in the plan can proceed.

### 6.5 Never do
- Never ask "should I continue?" or present a plan and wait. Just proceed.
- Never mark a chunk `done` with failing or skipped tests (except live-LLM quota skips, recorded as `⚠ external`).
- Never weaken a test, lower a coverage gate, add `# type: ignore` / `# noqa` / `any`, or skip a guardrail to make something pass. Fix the cause. If unavoidable, justify it in DECISIONS.md.
- Never rewrite or re-scaffold a working subsystem. Edit what the chunk needs.
- Never put status, test counts, or history into CLAUDE.md. Status goes in PROGRESS.md, history in BUILD_HISTORY.md.

---

## 7. Git conventions

- Branch per phase: `phase/19-cleanup-fallback`, `phase/20-escalation-email`, `phase/21-staff-api`, `phase/22-dashboard-ui`, `phase/23-knowledge-base`, `phase/24-widget`, `phase/25-analytics`, `phase/26-deploy-kit`, `phase/27-qa-launch`.
- One commit per chunk (or sub-chunk), Conventional Commits with the chunk id:
  `feat(escalation): collect email and create ticket via guarded tool [20.3]`
  Types: `feat`, `fix`, `refactor`, `test`, `docs`, `chore`, `build`, `ci`.
- The commit includes code, tests, migration, and the PROGRESS.md update together.
- Never commit `.env*` (except `.env.example` / templates), secrets, `node_modules`, build output, or large binaries.
- Pushing phase branches is allowed. Never force-push. Never push to `main`.

---

## 8. Verification standards

- **"Verified"** means a command was run in this session and passed, or a test exists and passes. Write the command in PROGRESS.md.
- **Live-LLM tests** (`backend/tests/agents/`, forced-provider gates): if they fail only because of provider quota/availability (429, 503, timeouts), record `⚠ external` with the error class, and do not count it as a code failure. Mark new live tests with `@pytest.mark.live_llm` and keep the existing `skip_if_quota_exhausted` behavior.
- **Fakes over network:** unit/integration tests never call real LLMs, SMTP, Slack, or paid APIs. Use fake providers (e.g. `respx` or an in-process fake), `aiosmtpd` or a mock transport, monkeypatched Slack.
- **Frontend:** `npm run lint`, `npx tsc --noEmit`, `npm run build` must pass; UI behavior is verified with Playwright from 22.6 on.
- A failing test you did not cause is still yours to fix or to document as `blocked-external` with evidence.

---

## 9. The build plan — phases 19–27, chunk by chunk

Phases 1–18 are built (summary in `docs/BUILD_HISTORY.md` after 19.1). Work strictly in this order. Each line: **id · what · spec § · Done when**.

### Phase 19 — Scope cleanup, known fixes, model fallback (spec §0, 6.1, 6.1.1, 7.5, 9.1, 12.1, 13, 19.2, 22.1)
- **19.0** · **Make CI green and split it (do this first; every later PR depends on it).** Known failure: the `test` job's "Ingest knowledge base" step crashes with `openai.OpenAIError: Missing credentials … OPENAI_API_KEY`. Cause: `backend/model_provider.py` builds `AsyncOpenAI(api_key=GEMINI_API_KEY, base_url=<Gemini OpenAI-compatible URL>)` **at import time**; in CI `GEMINI_API_KEY` is empty, so the openai SDK falls back to `OPENAI_API_KEY` and raises. We use Gemini through its OpenAI-compatible base URL; **no OpenAI key is ever needed.** Do:
  1. Make every LLM/embedding client **lazy** (built on first use via a cached factory, e.g. `get_llm_client()` / `get_embedding_client()`), so importing any backend module never needs a key. A missing key raises a clear `LLMConfigError("GEMINI_API_KEY is not set")` only when a call is actually made. `validate_required_secrets()` still refuses startup in production. Keep `build_traced_http_client` and existing metrics hooks working.
  2. Split CI into two workflows:
     - `.github/workflows/ci.yml` (every push/PR, **no API key needed**): `lint` (ruff check + format), `typecheck` (pyright), `test` (Postgres/Redis/Qdrant services, `alembic upgrade head`, unit + guardrail with coverage ≥ 80%, integration), `frontend` (lint, `tsc --noEmit`, build), `security` (pip-audit). Remove KB ingestion, RAG retrieval tests and live agent tests from it.
     - `.github/workflows/live-llm.yml`: triggers on `workflow_dispatch` and push/PR, but does real work **only when the `GEMINI_API_KEY` secret is set**. The `secrets` context is not allowed in a job-level `if`, so set `env: GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}` at job level and guard each step with `if: env.GEMINI_API_KEY != ''`. A first step prints "GEMINI_API_KEY not set, skipping live LLM checks" when empty, and the job still succeeds. Runs KB ingestion, `pytest backend/tests/rag/`, `pytest backend/tests/agents/ -m live_llm`, and `python -m evaluation.run_rag_eval`. Quota errors here are `⚠ external`, not failures of the PR gate.
  3. Tests that need embeddings/LLM but live outside `rag/`/`agents/` get `@pytest.mark.live_llm` and are excluded from `ci.yml` (`-m "not live_llm"`). Register the marker in `pyproject.toml`.
  4. Add a unit test: with `GEMINI_API_KEY` unset, `import backend.model_provider`, `import backend.rag.ingestion`, `import backend.main` all succeed, and calling the embedding/LLM factory raises `LLMConfigError`.
  5. Add `19.0` as the first row of the chunk table in `docs/PROGRESS.md` if it is missing. Add to "Needs from user": *"Add repository secret `GEMINI_API_KEY` (GitHub → Settings → Secrets and variables → Actions) so the live-LLM workflow can run. A free Gemini key is enough for CI."*
  6. Commit, push the phase branch, open the PR, and watch it: `gh run list --limit 5`, `gh run view <id> --log-failed`, `gh run watch <id>`. Fix until `ci.yml` is fully green.
  
  *Done when:* `ci.yml` run is green on the PR with no secrets; `live-llm.yml` is green when the secret exists or is cleanly skipped when it doesn't; import-without-key test passes; decision recorded in `docs/DECISIONS.md`.
- **19.1** · Baseline & housekeeping: `git tag v1-with-orders`; move the old CLAUDE.md content to `docs/BUILD_HISTORY.md`; move spec v1.0 to `docs/archive/spec-v1.md` and keep v2.0 at the root; create `docs/DECISIONS.md`; run all non-LLM suites and record the baseline counts in PROGRESS.md · *Done when:* tag exists, files moved, baseline recorded.
- **19.2** · Remove the Action Agent and order tools; Triage hands off to RAG + Escalation only; update agent instructions (order-tracking questions → RAG); delete/replace related tests and the order cases in `evaluation/routing_cases.json` · §7.1, 7.5 · *Done when:* `grep -ri "action_agent\|order_tools\|lookup_order_status\|check_refund_status"` finds nothing in code/tests; structural test asserts `triage.handoffs == [rag_agent, escalation_agent]`; suites green.
- **19.3** · Remove the verification system: `auth/verification.py`, `services/verification_service.py`, `tools/verification_tools.py`, `authorize_order_access`/`get_order_owner`, `VERIFICATION_REQUIRED`, `SupportContext.verified_customer_ids` and its Redis hydration, the verification harness and tests. Keep the generic tool-guardrail framework and `mask_emails` · §7.5 · *Done when:* grep for `verify_customer|verified_customer_ids|VERIFICATION_` is clean; suites green.
- **19.4** · Persistence ordering fix in `conversation_service` / `guardrails/runner.py` / `websocket/handler.py`: persist the user message before `message_received`, persist the assistant message before `response_completed`/terminal `error`; include `message_id` in `response_completed` · §12, 12.1 · *Done when:* a regression test forcing a fast-failing turn shows both rows committed before the terminal event; `test_full_conversation_flow_persists_to_postgres` passes.
- **19.5** · Config fixes: `ENVIRONMENT` canonical with `APP_ENV` alias + deprecation warning; `MODEL_NAME` truly read from env; `DATABASE_URL_DIRECT` used by Alembic `env.py` (fallback `DATABASE_URL`); exactly one migration run per deploy (Railway `releaseCommand` only, remove it from Dockerfile CMD/Procfile if duplicated); update `.env.example` · §6.1, 6.2, 22.1 · *Done when:* tests prove each alias/override; a grep shows a single migration invocation in deploy config.
- **19.6** · Rate-limit in-memory sliding-window fallback when Redis errors (WARNING log, approximate per process) · §13 · *Done when:* tests with Redis forced down still reject over-limit traffic.
- **19.7** · `tenant_id` filter on every repository query, plus a `tenant_id` payload filter on every Qdrant search · §19.2, 22.3 · *Done when:* a test inspects every repository function (or the compiled SQL) for the filter; retrieval tests green.
- **19.8** · Remove or staff-gate the unauthenticated ticket API; add one test per §9.1 limit row; enforce `MAX_CONCURRENT_WS` (close `1013`) · §9.1, 18.2 · *Done when:* no unauthenticated route returns ticket data (test); each limit has a passing test.
- **19.9** · `backend/llm/provider_config.py`: parse `LLM_1..5_*` (NAME, BASE_URL, API_KEY, MODEL, TIER, RPM, RPD, FLAGS) with `GEMINI_API_KEY`/`MODEL_NAME` aliases for provider 1; validation errors at startup in production; `LLM_FORCE_PROVIDER` refused in production · §6.1.1, 22.1, 22.2 · *Done when:* unit tests cover parsing, aliases, validation, force-provider rules.
- **19.10** · `backend/llm/provider_health.py`: per-provider state `ok|cooling|open` in Redis with in-memory fallback; classification rules (quota-429, short 429, 5xx/timeout breaker 5-in-60s → open 30 s, 401/403 → open 1 h, 400 → per-call skip); proactive RPM/RPD budgets. Remove v1's global circuit breaker · §6.1.1 · *Done when:* unit tests for every rule using a fake clock.
- **19.11** · `backend/llm/fallback_model.py`: `FallbackChatModel` implementing the Agents SDK `Model` interface for non-streaming `get_response`; ordered selection, 1 quick retry only on timeout/5xx, instant failover on 429; per-provider `ModelSettings` shaping via FLAGS; provider-neutral tool-call IDs; `model_provider.py` exports `chat_model`; all agents use it · §6.1, 6.1.1 · *Done when:* fake-provider tests: primary quota-429 → #2 answers in the same call; cooling provider skipped with zero requests; mixed-provider handoff turn completes; structural test that every agent's model is `chat_model`.
- **19.12** · Streaming failover (`stream_response`): switch silently before the first delta; mid-stream failure → `response_retracted{reason:"provider_switch", replacement:""}` then fresh deltas from the next provider. Frontend `ChatWidget` handles `provider_switch` by clearing partial text and showing the typing indicator · §6.1.1, 9.2, 20.3 · *Done when:* backend tests for both cases; `tsc`/lint/build clean.
- **19.13** · Embedding key fallback (same model on `EMBEDDING_FALLBACK_API_KEY`), 24 h Redis cache of query embeddings (SHA-256 of normalized query), `KB_UNAVAILABLE` tool result + RAG Agent instruction to offer a ticket · §6.1.1, 7.2 · *Done when:* tests for paid-fail → free-key, both-fail → `KB_UNAVAILABLE`, cache hit avoids an API call.
- **19.14** · LLM observability: `metadata.llm_provider`/`llm_model` on assistant messages; metrics `llm_requests_total{provider,model,status}`, `llm_failover_total{from,to,reason}`; `/health` `llm` = ok/degraded/down; `llm_usage_daily` table (+ migration) upserted per provider/model; team alert (Slack/email via existing senders, max 1/provider/hour) after 5 min on fallback or on 401/403 · §6.1.1, 11.1, 15 · *Done when:* tests for each; `/metrics` scrape shows new series.
- **19.15** · **Phase gate:** all non-LLM suites green, coverage ≥ 80%; forced-provider live gate for every provider whose keys exist (others `blocked-external`); update `.env.example`; PR · §25 Phase 19 · *Done when:* acceptance criteria in spec §25 Phase 19 recorded with evidence.

### Phase 20 — Escalation redesign & email (spec §7.3, 8, 11.1, 13, 16, 17, 20.3)
- **20.1** · Ticket model changes + migration: `number` (sequence, shown `T-000142`), `customer_email`, `customer_name`, `customer_language`, `issue_description`, `priority` enum, `assigned_to` FK (nullable; FK added in 21.1 if `staff_users` doesn't exist yet: use a nullable UUID now, constrain later), `customer_email_status`, rename `notification_status` → `team_notification_status`, `resolved_at`; migrate `customer_reference` emails into `customer_email`, then drop it (documented destructive step) · §11.1 · *Done when:* upgrade+downgrade tested on local Postgres; model tests updated.
- **20.2** · `services/ticket_service.py`: create (transaction, `ticket_events` hook point), duplicate detection (open ticket in session → return it), ticket rate limits (2/session/24 h, 5/IP/h, 3/email/24 h), mark conversation `ESCALATED` · §7.3, 13 · *Done when:* service tests for create, duplicate, each limit.
- **20.3** · `create_support_ticket` tool with the spec signature + tool guardrail: `email-validator`, language allowlist (`en, ur, ur-Latn, ar, es, fr, hi`, else `en`), priority enum, length limits, control-char/HTML stripping, structured results · §7.3, 8 · *Done when:* unit tests for every validation branch and result string; prompt-injection test cannot change recipients or bodies.
- **20.4** · Escalation Agent instructions (ask email + issue, optional name, confirm odd emails, outcomes for each result string, fallback contact after 2 invalid emails, chat remains usable); Triage/RAG escalation triggers; WS `escalation` event carries `ticket_number`; remove "WhatsApp" from customer messaging · §7.1–7.4, 12 · *Done when:* structural tests on instructions; live agent tests (en, ur, ur-Latn, ar) or `⚠ external`.
- **20.5** · `backend/notifications/`: async SMTP transport (Brevo defaults, STARTTLS, 10 s timeout, 3 retries 2/4/8 s) running after commit as a background task; template loader with `en` fallback; customer confirmation templates in 7 languages (`dir="rtl"` for ar/ur), HTML-escaped customer text, `Reply-To: SUPPORT_REPLY_TO` · §17.1, 17.2 · *Done when:* render tests for all 7 languages; transport tested with a local fake SMTP server.
- **20.6** · Team notification email (to `ESCALATION_EMAIL_TO`, comma-separated) + Slack Block Kit, both with `${DASHBOARD_URL}/dashboard/tickets/<id>`; per-channel status fields; reconciliation task retries both channels · §17.3 · *Done when:* tests for success, partial failure, total failure → reconciliation resends.
- **20.7** · Widget: `EscalationCard` (ticket number + "We'll email you at …"); **fallback ticket form** shown when the backend reports all LLM providers down: `POST /api/widget/fallback-ticket` (session token required; body `{email, issue, language}`; same validation, limits, emails as the tool; `summary_for_staff = "Submitted via fallback form (AI unavailable)"`) · §6.1.1, 20.3 · *Done when:* backend tests for the endpoint; widget builds; record this endpoint in DECISIONS.md (spec names the form, not the route).
- **20.8** · **Phase gate:** live escalation in 4 languages; real Brevo send to Gmail + Outlook inboxes if credentials exist (else `blocked-external`); PR · §25 Phase 20.

### Phase 21 — Staff auth & dashboard API (spec §4.2, 4.3, 11.1, 18.2, 18.5)
- **21.1** · Tables + migration: `staff_users`, `password_reset_tokens`, `ticket_notes`, `ticket_events` (+ FK on `tickets.assigned_to`); `auth/staff_auth.py` (argon2id, JWT in httpOnly/Secure(prod)/SameSite=Lax cookie, `STAFF_JWT_SECRET`, `require_staff`, `require_admin`, CSRF header `X-Requested-With: dashboard` on mutations); `scripts/create_admin.py` (password via prompt only) · *Done when:* unit tests for hashing, JWT expiry, deps, CLI.
- **21.2** · Auth endpoints: login (lockout 5 fails/15 min per email+IP), logout, me, update me (name/password, min 10 chars), password-reset request/confirm (30 min single-use token, email template), staff invite email template · *Done when:* integration tests incl. lockout and reset flow.
- **21.3** · Ticket endpoints: list (filters status/priority/language/assignee/q/from/to, pagination 25/max 100, sort), detail (ticket + transcript + notes + events), PATCH (status/priority/assignee → `ticket_events`; RESOLVED/CLOSED syncs conversation), notes, resend confirmation, delete customer data (admin) · *Done when:* integration tests for each, incl. audit rows and conversation sync.
- **21.4** · Conversation endpoints: list (date, language, message count, status, escalated, 👎 count) and detail (transcript + linked ticket) · *Done when:* integration tests.
- **21.5** · Users CRUD (admin), `GET /api/staff/llm/status` (no keys), and authenticated route stubs for KB / analytics / widget-settings returning `501` until their phases · *Done when:* tests.
- **21.6** · **Phase gate:** parametrized role matrix (agent → 403 on every admin route; anonymous → 401 everywhere), cookie flags, CSRF header enforced, no response contains `password_hash`/tokens; PR.

### Phase 22 — Dashboard frontend (spec §4.3, 18.1, 18.4, 18.5)
- **22.1** · Next.js rewrites `/api/backend/:path*` → `BACKEND_URL`; `lib/api.ts` (typed client, CSRF header, 401 → login); auth guard; layout + nav; Login / Forgot / Reset pages; `/dashboard` headers `frame-ancestors 'none'`, `X-Robots-Tag: noindex` · *Done when:* lint/tsc/build clean; manual run against local backend works.
- **22.2** · Tickets list page: filters, search, sort, pagination, 20 s polling, empty/loading/error states, responsive table → cards on mobile.
- **22.3** · Ticket detail page: header controls (status/priority/assignee), customer card (copy email, `mailto:` with `Re: [T-000142] …`), staff summary, original-language issue, transcript (`dir="auto"`), notes, event timeline, email status + resend, delete customer data (admin).
- **22.4** · Conversations list/detail; Overview page (counts + AI model status strip from `/api/staff/llm/status`).
- **22.5** · Team page (admin: invite, role, deactivate) and Account page.
- **22.6** · **Phase gate:** Playwright installed and in CI; E2E: widget escalation → staff logs in → assigns → notes → resolves → visible under Resolved; 375 px viewport run; RTL transcript check; dashboard not frameable; PR.

### Phase 23 — Knowledge base management (spec §19.3–19.5, 18.1, 18.2)
- **23.1** · `knowledge_documents` new columns (`title, category, language, content, source_type, original_filename, updated_by`) + migration; seed importer (`--seed-from knowledge_base/`, upsert by path/checksum); ingestion reads from Postgres · *Done when:* full + incremental ingestion from DB pass existing RAG tests.
- **23.2** · `rag/extract.py` (md/txt as-is, pdf via `pypdf`, docx via `python-docx`; ≤ 5 MB; reject encrypted/image-only PDFs) + KB CRUD endpoints (admin); delete removes Qdrant chunks · *Done when:* tests per format + delete.
- **23.3** · Debounced auto-sync (30 s after last change) + `POST /sync` (409 on lock, last-run result stored) + `POST /test-query` (top chunks + scores) · *Done when:* tests incl. lock contention.
- **23.4** · `knowledge_base/_template/` starter docs: about-us, contact, shipping-and-delivery-times, order-tracking (courier + tracking URL placeholder), returns, exchanges, refunds, payment-methods, warranty, faq, products-overview · *Done when:* files exist with clear fill-in placeholders.
- **23.5** · Dashboard Knowledge Base page: list, upload, editor, FAQ quick-add, delete, Sync + last result, "Test a question".
- **23.6** · **Phase gate:** live test: change return window 7 → 14 days → sync → widget answers 14; RAG eval ≥ targets; dashboard-created docs survive app restart; PR.

### Phase 24 — Widget productization (spec §5.1, 10, 20)
- **24.1** · `widget_settings` table + migration (seeded from `BUSINESS_NAME`); `GET /api/widget/config` (public, no secrets, 60 s cache); staff GET/PUT settings; logo upload (≤ 500 KB; re-encode raster; sanitize or reject SVG) · *Done when:* tests incl. "no secret fields in public config".
- **24.2** · `/widget` CSP `frame-ancestors` from `allowed_embed_origins` (env fallback) · *Done when:* test page on a non-allowed origin cannot frame it.
- **24.3** · `widget-loader.js`: renders the launcher bubble itself, lazy-creates the iframe on first open, `data-position`/`data-open`/`data-language`, idempotent, never throws into host page, **< 10 KB gzipped**, unread badge via `postMessage` · *Done when:* size check script in CI; double-load test page shows one widget.
- **24.4** · Widget UI from config: brand color/logo/name, greeting, ≤ 4 quick-question chips, markdown subset (bold/italic/lists/safe links), typing indicator, error states (connection lost, rate-limited countdown, degraded + fallback form), privacy line.
- **24.5** · RTL (`dir="auto"` on bubbles/input, Noto Nastaliq Urdu + Noto Naskh Arabic via `unicode-range`), dark mode, a11y (focus trap, `aria-live`, labels, contrast), mobile (full screen < 768 px, safe-area, keyboard keeps input visible), widget JS ≤ 150 KB gzipped.
- **24.6** · `message_feedback` table + `POST /api/messages/{id}/feedback` (session token, ownership check, one per message) + 👍/👎 UI with optional comment.
- **24.7** · Dashboard Widget Settings page: all fields, contrast warning, allowed websites, live preview, Install tab with copy snippet + guide links, powered-by toggle.
- **24.8** · `docs/install/`: html, wordpress, shopify, wix, webflow, squarespace, nextjs-react, google-tag-manager, troubleshooting.
- **24.9** · **Phase gate:** axe-core scan (no serious/critical), loader size, Playwright embed tests (plain HTML page, strict-CSP page, mobile viewport, RTL conversation), test-matrix results documented in `docs/install/test-matrix.md` (manual browsers marked `blocked-external` if unavailable); PR.

### Phase 25 — Analytics & usage (spec §15, 18.1, 18.6)
- **25.1** · `metadata.rag_abstained` set when the KB tool returns zero chunks; `agent_name` in agent/tool logs; metrics `tickets_created_total`, `emails_sent_total`, `feedback_total`, `staff_logins_total`.
- **25.2** · `analytics_service` + endpoints: summary, timeseries, unanswered (paired with preceding user message, grouped by normalized text), usage per provider with estimated cost from `LLM_PRICE_*` · *Done when:* SQL results match hand-computed fixtures.
- **25.3** · Analytics page: charts (conversations, tickets, AI-resolved %, escalation %, languages, 👍/👎, tokens/cost per provider, fallback rate), Unanswered list with "Add to knowledge base" (prefilled editor). Agents see the reduced version.
- **25.4** · **Phase gate:** charts render at 375 px; out-of-KB question appears under Unanswered; PR.

### Phase 26 — Per-client deployment kit (spec §2.1, 22.1, 22.2, 24)
- **26.1** · `deploy/.env.client.template` (every var in spec §22.1 with comments) and the production secrets validation list exactly as spec §22.2 · *Done when:* test: each missing required var refuses startup in production with a clear log line.
- **26.2** · `deploy/client-onboarding-runbook.md`, `client-onboarding-checklist.md`, deliverability checklist (SPF/DKIM/DMARC), go-live smoke test script/checklist (spec §24.3), update `README.md`.
- **26.3** · CI: confirm the Playwright job (added in 22.6) runs in `ci.yml` without secrets and the loader size check (24.3) is in `ci.yml`; document the two workflows, branch protection (require `ci.yml` jobs, not `live-llm.yml`), and multi-service auto-deploy from one `main` in README.
- **26.4** · Provision a fresh "demo" client by following only the runbook. **Requires the user's platform access → `blocked-external`**: prepare everything, then list the exact steps for the user in PROGRESS.md "Needs from user".

### Phase 27 — Final QA & launch (spec §21, 25 Phase 27, 26)
- **27.1** · All suites green incl. live agents with a paid key; coverage ≥ 80%.
- **27.2** · Load test 10/25/50 users + 20 concurrent escalations; record p95 first-token latency (target < 5 s at 50) and crashes (target 0).
- **27.3** · Security pass: `pip-audit`, `npm audit --omit=dev`, security-header checks, auth/role tests, secrets grep.
- **27.4** · `docs/DOD_REPORT.md`: every item of spec §26 with evidence or `blocked-external`; native-speaker review checklist for Urdu/Roman Urdu/Arabic replies and email templates (external). Final PR.

---

## 10. Coding standards

**Python**
- Type hints everywhere; `pyright` basic mode clean. Pydantic v2 models for every request/response body; never return ORM objects from routes.
- Async all the way (DB, Redis, HTTP, SMTP). No blocking I/O in request paths. CPU-heavy work (PDF extraction) via `asyncio.to_thread`.
- Logging: `structlog`/stdlib logger from `observability`, never `print`. Log events as `snake_case` names with structured fields; never log secrets or raw PII.
- Errors: raise domain exceptions in services; translate to HTTP/WS errors at the edge with safe messages. No bare `except:`; catch narrowly.
- Background tasks started in `main.py` lifespan **sleep first, then run** (see G4).
- Function tools: thin wrappers with precise docstrings (`Args:` is what the LLM reads), defined before the agents that use them, delegating to services.
- Agent instructions live in the agent module as one clear string; customer-facing text examples in English, with the multilingual rule last.

**TypeScript / React**
- `strict` on; no `any`, no `@ts-ignore`. Server data typed from `lib/api.ts` types.
- Function components + hooks. Tailwind only (no inline style objects except dynamic brand color via CSS variables).
- Nothing secret in `NEXT_PUBLIC_*`. All dashboard calls go through `/api/backend/*` rewrites; the widget talks to the backend directly (WSS + HTTPS).
- Every async UI has loading, empty, and error states. Every interactive element is keyboard reachable and labelled.

**Database**
- UUID primary keys (except human-readable sequences like ticket `number`), `created_at`/`updated_at` timestamps with timezone, `tenant_id` indexed.
- Every query goes through `db/repository.py` (or a repository module per aggregate) and filters by `tenant_id`.
- Indexes for every filter the dashboard uses (status, priority, created_at, language, assigned_to).

**API**
- Staff routes under `/api/staff/*`, public routes under `/api/sessions`, `/api/widget`, `/api/messages`. JSON errors `{ "error": { "code": "...", "message": "..." } }`.
- Pagination `?page=&page_size=` → `{ items, page, page_size, total }`.
- `429` responses include `Retry-After`; WS errors `{type:"error", code, message, retry_after?}`.

**Tests**
- Names state behavior: `test_duplicate_escalation_returns_existing_ticket`.
- Integration tests use the real local Postgres/Redis/Qdrant from docker compose, isolated per test (transaction rollback or unique `tenant_id`).
- No real network to paid/external services in unit/integration tests.

---

## 11. Definition of Done (per chunk)

A chunk is `done` only when **all** are true:
1. The chunk's "Done when" items are met and verified by commands/tests run this session.
2. New/changed behavior has tests; bugs have regression tests.
3. `ruff check`, `ruff format --check`, `pyright`, unit+guardrail suite with coverage ≥ 80% are green; integration and frontend checks green if touched.
4. Migrations (if any) upgrade and downgrade cleanly on local Postgres.
5. No rule in §5 is violated (re-read it when touching agents, tools, auth, email, or DB).
6. `.env.example` / templates updated for any new env var; docs updated for any new command.
7. `docs/PROGRESS.md` updated (status, commit, verification command, notes) and committed with the code.

---

## 12. Gotchas (learned the hard way — read before touching these areas)

- **G1 Alembic + `.env`:** running Alembic from `backend/` makes pydantic-settings miss the root `.env` and silently migrate the *local docker* DB. Always export the env first (§4) or set `DATABASE_URL` explicitly.
- **G2 Neon pooler:** app uses the **pooled** URL; Alembic uses the **direct** URL (`DATABASE_URL_DIRECT`). Migrations through the transaction pooler are unreliable. Occasional pooler timing flakes in tests are not code defects; re-run once before investigating.
- **G3 Gemini free quota:** free-tier daily limits exhaust quickly during live tests (`RateLimitError`, `503 high demand`, `APITimeoutError`). Treat as external. The fallback chain exists for exactly this.
- **G4 Background tasks & event loops:** the shared async DB engine binds its pool to the first event loop that uses it. Background tasks must sleep first, then run, so short-lived `TestClient` apps never trigger a real pass on a foreign loop.
- **G5 `SESSION_SECRET=""` in dev** disables WS token enforcement by design (keeps tests/dev simple). In production it is required (≥ 32 chars) and startup refuses without it.
- **G6 RAG parameters are not spec v1's:** chunks are **800/100 characters** (not tokens), vectors **3072** dims, score threshold **0.6**, collection `{tenant_id}_knowledge_base`. Do not "fix" these to v1 numbers.
- **G7 Load testing from one machine:** all simulated users share one IP; raise `RATE_LIMIT_WS_CONNECTIONS_PER_IP` via env for the run only. Never change the default.
- **G8 Vercel cannot proxy WebSockets.** The widget connects directly to the backend over WSS; therefore `ALLOWED_ORIGINS` must contain the **widget host** (not the client's marketing site). The dashboard uses Next.js rewrites for same-origin cookies.
- **G9 `X-Frame-Options: ALLOW-FROM` is dead.** Use CSP `frame-ancestors` only.
- **G10 Railway filesystem is ephemeral.** Anything created at runtime (KB docs, logos) goes to Postgres (logos: as bytes/data URL in `widget_settings` or Postgres large object), never to local disk.
- **G11 Embeddings can't fall back to another model** (different vector space). Only key fallback on the same model.
- **G12 OpenRouter `:free` models rotate out without notice** and have small daily caps (50/day, 1,000/day after a one-time $10 credit). Keep them last in the chain and expect 404/"model not found" → treat as `open` for 1 h and alert.
- **G13 Free LLM tiers may log prompts.** Never enable a new free provider without noting it in DECISIONS.md and the client's dashboard provider list.
- **G14 `rate_limit_service.check_session_and_ip`** returns `(allowed, reason, retry_after_seconds)`; keep the tuple contract when extending.
- **G15 Iframe storage is partitioned per top-level site** in modern browsers. That is desired: each client site gets its own widget session.
- **G17 No API clients at import time.** Building `AsyncOpenAI(...)` (or any network client) at module import crashes every importer when the key is empty, and with `api_key=None` the openai SDK falls back to `OPENAI_API_KEY` and reports a misleading "Missing credentials" error. Always create clients lazily through a cached factory. The Gemini key + Gemini OpenAI-compatible `base_url` is the correct setup; never add an OpenAI key.
- **G18 CI has no secrets by default.** `.env` is never pushed. Anything needing `GEMINI_API_KEY` runs only in `live-llm.yml`, which reads the GitHub Actions secret. `ci.yml` must pass with zero secrets.
- **G16 Brevo free plan = 300 emails/day** (≈150 escalations/day at 2 emails each). Sender must be verified; authenticate the domain (SPF/DKIM/DMARC) for inbox placement.

---

## 13. When you are unsure

1. Re-read the cited spec section and spec §5/§27–28 of this file's rules.
2. Look for an existing pattern in the codebase and follow it.
3. Pick the simplest option that keeps the customer safe, the business safe, and the system reliable.
4. Write it in `docs/DECISIONS.md` (`## D-NNN Title` · context · decision · consequences, 3–6 lines) and **continue**. Do not stop to ask unless it is a hard stop (§6.4).
