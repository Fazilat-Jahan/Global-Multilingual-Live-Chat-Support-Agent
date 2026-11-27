# Presentation Guide for the Global Multilingual Live Chat Support Agent

---

## 1️⃣ Tech‑Stack Audit

| Component | What is it? (one‑liner) | Used? | Why was it chosen? | Why this over alternatives? | Where is it used (file/folder) |
|---|---|---|---|---|---|
| **FastAPI** | Modern async web framework for Python. | ✅ Used | Provides HTTP + WebSocket API with high performance and automatic docs. | Native async support, easy integration with Pydantic and Starlette. | `backend/main.py`, `backend/api/*`, `backend/websocket/handler.py`
| **uvicorn** | ASGI server that runs FastAPI. | ✅ Used | Runs the app in development (`--reload`) and production. | Simple, performant, supports HTTP/2 and websockets. | `backend/main.py` (run via `uvicorn backend.main:app`)
| **Pydantic v2** | Data validation / settings library. | ✅ Used | Strong type‑checking for request/response models and config. | Newer version with `Settings` integration, better performance. | `backend/config.py`, request/response models in `backend/api/*`
| **pydantic‑settings** | Loads configuration from env/.env files. | ✅ Used | Centralised configuration, no hard‑coded secrets. | Works seamlessly with Pydantic models. | `backend/config.py`
| **python‑dotenv** | Loads `.env` files into environment. | ✅ Used | Allows developers to set env vars locally. | Simple, fits the project’s dev workflow. | `backend/config.py` (via `load_dotenv`)
| **openai‑agents** | Agents SDK that handles LLM orchestration, handoffs, tool calling. | ✅ Used | Core of the multi‑agent routing, guardrails, streaming. | Native handoff mechanism (required by spec) – no custom routing. | All agent definitions (`backend/agents/*.py`) and guardrails (`backend/guardrails/*.py`).
| **openai** | Official OpenAI client library. | ⚠️ Partially used | Imported indirectly by `openai‑agents` for HTTP calls. | Needed by the SDK; not imported directly in code. | Internally inside `openai‑agents`.
| **asyncpg** | Async PostgreSQL driver. | ✅ Used | Provides async DB connections for SQLAlchemy. | Async‑first, high performance. | `backend/db/connection.py`, SQLAlchemy engine URL.
| **SQLAlchemy (asyncio)** | ORM for relational DBs. | ✅ Used | Defines models, migrations, and DB queries. | Mature, async support, works with Alembic. | `backend/db/models.py`, `backend/db/repository.py`.
| **redis** | Async Redis client. | ✅ Used | Session cache, rate‑limit store, verification state. | Fast key‑value store, fits TTL‑based state. | `backend/services/*`, `backend/auth/*`.
| **qdrant‑client** | Vector‑search client. | ✅ Used | Stores multilingual embeddings, performs similarity search. | Open‑source, easy to self‑host, supports HNSW indexes. | `backend/rag/*` (ingestion, retrieval).
| **httpx** | Async HTTP client. | ✅ Used | Wraps Gemini calls with request/response logging. | Async, supports event hooks for tracing.
| **pyyaml** | YAML parser. | ⚠️ Unused | Declared in dependencies but not imported anywhere. | Might be left over from earlier prototyping. | –
| **langdetect** | Language‑detection library. | ✅ Used | Detects user language for multilingual rule \& guardrails. | Simple, deterministic, fits spec 3. | `backend/guardrails/security.py`
| **alembic** | DB migration tool. | ✅ Used | Manages schema evolution, versioned migrations. | Works with SQLAlchemy, required for production migrations. | `backend/db/migrations/*`
| **structlog** | Structured logging library. | ✅ Used | Emits JSON logs with trace IDs for observability. | Allows per‑request context via `contextvars`. | `backend/observability/logging_config.py`, various modules.
| **prometheus‑client** | Metrics exporter. | ✅ Used | Exposes `/metrics` endpoint with counters/histograms. | Standard for scraping by Prometheus; matches spec 15.1.
| **pytest** (and plugins) | Testing framework. | ✅ Used | Unit, integration, guardrail, RAG, agents tests. | Widely adopted, async support via `pytest‑asyncio`.
| **ruff** | Linter/formatter. | ✅ Used | Enforces code style, catches bugs. | Fast, integrates with CI.
| **pyright** | Static type checker. | ✅ Used | Checks type correctness. | Works with Python 3.11, integrates in CI.
| **pip‑audit** | Dependency vulnerability scanner. | ✅ Used | Scans for known CVEs. | Simple CLI, part of CI security checks.
| **Docker** | Container platform. | ✅ Used | Packs the backend for reproducible deployment. | Industry‑standard, works with Railway/Vercel.
| **docker‑compose** | Multi‑container orchestration for local dev. | ✅ Used | Spins up Postgres, Redis, Qdrant together. | Easy local dev setup.
| **Node.js / npm** | JavaScript runtime \& package manager. | ✅ Used | Builds the Next.js frontend widget. | Required for the React/TS ecosystem.
| **Next.js 14** | React framework with server‑side rendering. | ✅ Used | Provides the embeddable chat widget UI. | Modern, supports TypeScript, easy Vercel deploy.
| **Tailwind CSS** | Utility‑first CSS framework. | ✅ Used | Styles the widget responsively with minimal CSS. | Fast styling, matches design constraints.
| **Google Gemini** | LLM accessed via OpenAI‑compatible endpoint. | ✅ Used (via `model_provider.py`) | Powers the conversational agents and multilingual embeddings. | Multilingual embeddings, free tier for dev, fits spec 1.
| **Gemini‑embedding‑001** | Multilingual embedding model (3072‑dim). | ✅ Used | Generates vectors for RAG retrieval across languages. | Provides required dimensionality for Qdrant.
| **SMTP** (email) | Email sending protocol. | ✅ Used | Sends escalation notifications to support staff. | Simple, works with any mail server.
| **Slack Incoming Webhook** | Simple HTTP webhook to post messages to Slack. | ✅ Used | Notifies human team in real time about escalations.
| **HMAC‑SHA256** | Cryptographic hash for signing session tokens. | ✅ Used | Secures anonymous WebSocket session tokens. | Strong, standard, easy to verify.

### Unused / Dead Dependencies
- `pyyaml` – declared but never imported; can be removed.
- Direct import of `openai` – not used; the SDK pulls it internally.

### Unused / Mis‑documented Env Vars (from `.env.example`)
| Variable | Reason it is currently unused |
|---|---|
| `REDIS_URL` (if left empty) | Some local scripts fall back to `redis://localhost:6379/0`; an empty value would cause a runtime error.
| `QDRANT_API_KEY` | Qdrant runs locally without auth; the key is only needed for hosted Qdrant Cloud.
| `SMTP_HOST`, `SMTP_USER`, `SMTP_PASSWORD` | If not set, escalation email sending is silently skipped (logged only).
| `SLACK_WEBHOOK_URL` | Same as SMTP – if empty, Slack notifications are skipped.
| `ADMIN_API_KEY` | Required for knowledge‑base re‑ingestion endpoint; if empty the endpoint returns 403.
| `WIDGET_ALLOWED_EMBEDDERS` (frontend) – documented but not read at runtime; the CSP is baked into `next.config.mjs`.

---

## 2️⃣ Project Analysis

### 📌 Problem Statement \& Target Users
- **Problem**: Companies need a cheap, multilingual live‑chat assistant that can answer FAQs, look up order information, and hand off to a human when needed – *without* requiring the customer to log in.
- **Who benefits**: E‑commerce sites, SaaS help centers, and any business that wants instant, language‑agnostic support at scale.

### 📂 Folder Structure (high‑level overview)
```
.
├─ backend/               # Python backend (FastAPI, agents, DB, services)
│   ├─ agents/            # Triage, RAG, Action, Escalation definitions
│   ├─ tools/             # @function_tool implementations (order lookup, ticket, verification)
│   ├─ guardrails/         # Input / output / tool guardrails \& security checks
│   ├─ rag/               # Chunking, embeddings, ingestion, retrieval
│   ├─ auth/               # Mock auth + verification provider
│   ├─ services/          # Business logic (escalation, rate limiting, verification)
│   ├─ db/                # SQLAlchemy models, repository, Alembic migrations
│   ├─ websocket/         # Stable WS protocol, connection manager, queue
│   ├─ api/               # REST endpoints (health, tickets, admin, sessions)
│   ├─ observability/      # Logging \& Prometheus metrics
│   ├─ model_provider.py   # Gemini + OpenAI‑Agents wiring (single instance)
│   └─ main.py            # FastAPI app bootstrap
├─ frontend/              # Next.js widget UI
│   ├─ app/               # Pages (demo site, widget iframe)
│   ├─ components/        # Chat UI components
│   ├─ lib/               # WS client, session helper
│   └─ public/            # `widget-loader.js` \& demo HTML
├─ knowledge_base/        # FAQ / policy / product docs (source for RAG)
├─ evaluation/           # Fixed RAG evaluation datasets + runner
├─ docker‑compose.yml      # Local Postgres / Redis / Qdrant containers
├─ Dockerfile             # Backend container image
├─ railway.toml           # Railway deployment config (backend)
├─ pyproject.toml         # Python dependencies \& tool config
└─ README.md, CLAUDE.md   # Project overview \& phase‑by‑phase spec
```

### 📈 Complete Data Flow (from user message to reply)
1. **Widget** loads (`widget-loader.js`) → creates an `<iframe>` pointing to `/widget` and opens a **WSS** connection.
2. User types a message; the frontend sends a **`user_message`** WS event (with a UUID `message_id`).
3. **WebSocket handler** (`backend/websocket/handler.py`) validates the optional session token, applies rate‑limit, and pushes the message onto a **per‑session `MessageQueue`**.
4. The queue drains one turn at a time:
   - Calls **`stream_message`** → `guardrails.runner._forward_turn`.
   - **Input guardrails** run first (prompt‑injection, abuse, length, unsupported).
   - **Triage Agent** runs, detects language via `langdetect` and classifies intent.
   - Depending on classification, the **Agents SDK** performs a **native handoff** to either the **RAG**, **Action**, or **Escalation** agent (no custom if/else).
   - The specialist agent may call a **tool** (`@function_tool`). Before the tool body runs, **tool guardrails** enforce authorization, business‑rule validation, and input checks.
   - **Output guardrails** run on the final text (leaked internals, unsafe language, policy compliance). If a guardrail trips after streaming started, a **`response_retracted`** event swaps the partial text with a safe fallback.
   - The final text is streamed back as `response_delta` events; when completed, `response_completed` is emitted and the turn is persisted to **PostgreSQL** (`Message` rows) with the responsible agent name.
5. If the turn involved **Escalation**, `escalation_service` creates a ticket, sends Email + Slack, and tells the user (in their language) that a human will follow up.
6. The **session ID** (stored in a cookie/localStorage) lets the client reconnect; the backend reloads the conversation history from PostgreSQL and resumes the same agent context.

### ✅ Features (status)
| Feature | Status | Notes |
|---|---|---|
| Multilingual language detection \& consistent replies | ✅ Fully implemented (rule #3 in every agent) |
| Native handoffs via OpenAI‑Agents SDK | ✅ Verified by reading `triage_agent` handoffs list |
| Retrieval‑augmented generation (cross‑lingual) | ✅ Works; Qdrant collection `tenant_id_knowledge_base` holds 3072‑dim vectors |
| Order / refund lookup tools with verification flow | ✅ Implemented (`order_tools`, `verification_tools`, guardrails). Mock data only – real DB integration pending. |
| Escalation ticket creation + Email/Slack notifications | ✅ Implemented; real send only when SMTP/Slack env vars are set |
| Guardrails (input, output, tool) | ✅ All three layers active, unit‑tested |
| Streaming guardrail retraction (`response_retracted`) | ✅ Implemented in `runner.stream_turn` |
| Session persistence across reconnects | ✅ Implemented; bug noted where a fast‑failing turn could persist zero messages (see Known Issues) |
| Rate limiting (per‑session, per‑IP, global LLM) | ✅ Implemented; per‑session, per‑IP, global limits enforced via Redis |
| Health endpoint with deep dependency checks | ✅ Implemented (`/health`) |
| Prometheus metrics (`/metrics`) | ✅ Implemented (9 spec‑matched metrics) |
| Horizontal scaling of WebSocket state | ⚠️ Missing – connection manager lives in‑process only |
| Real authentication (OAuth / JWT) | ⚠️ Mock only – `authentication.py` has a hard‑coded dict |
| Comprehensive tests (unit + integration) | ✅ 255+ tests pass (non‑LLM); live Gemini quota caused some external failures |
| Production deployment (Railway + Vercel) | ✅ Configured; live URL not verified in this sandbox |

### 🛠️ How to Run Locally (step‑by‑step)
1. **Clone \& copy env**
   ```bash
   git clone <repo‑url>
   cd "Global Multilingual Live Chat Support Agent"
   cp .env.example .env
   # edit .env – at minimum set GEMINI_API_KEY, SESSION_SECRET, and keep defaults for DB/Redis/Qdrant.
   ```
2. **Start infrastructure**
   ```bash
   docker compose up -d postgres redis qdrant
   ```
3. **Create Python virtual env \& install deps**
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate   # Windows: .venv\Scripts\activate
   pip install -e ".[dev]"
   ```
4. **Bootstrap the database**
   ```bash
   python -m backend.scripts.init_db   # creates tables based on SQLAlchemy models
   ```
5. **Ingest the knowledge base**
   ```bash
   python -m backend.rag.ingestion   # loads sample docs, embeds, upserts to Qdrant
   ```
6. **Run the backend**
   ```bash
   uvicorn backend.main:app --reload --host 0.0.0.0 --port 8000
   ```
   Verify `GET http://localhost:8000/health` returns `{"status":"ok","dependencies":{"database":"ok","redis":"ok","qdrant":"ok","model_provider":"ok"}}`.
7. **Run the frontend**
   ```bash
   cd frontend
   npm install
   cp .env.local.example .env.local   # set NEXT_PUBLIC_WS_URL if backend runs elsewhere
   npm run dev
   ```
   Open `http://localhost:3000` – you should see a demo page with a floating chat button.

### ⚡ Honest Weaknesses \& Limitations
- **Mock auth \& order data** – only in‑memory dictionaries; a real shop would need an orders service integration.
- **Single‑process WebSocket state** – not horizontally scalable; sticky sessions would be required for multiple backend replicas.
- **Gemini quota dependency** – free‑tier limits can cause live tests to be skipped; production should use a paid key.
- **Tool guardrails rely on regex checks**; sophisticated prompt‑injection could slip through.
- **Rate‑limit implementation is fixed‑window** – may allow brief bursts at window boundaries.
- **No UI for human agents** – tickets are created but there is no dashboard in the MVP.
- **Email/Slack notifications are optional** – if env vars are unset, escalations are logged only.
- **No horizontal scaling of Redis‑backed verification state** – a single Redis instance is a single point of failure.

---

## 3️⃣ Presentation Preparation

### 3.1 30‑second Elevator Pitch (non‑technical audience)
"Our system adds a smart chat window to any website. A visitor can type a question in **any language** – Urdu, Spanish, Arabic, you name it – and the AI instantly answers from the company’s own FAQ or product docs. If the visitor asks about their order, the bot securely checks their email before showing any info. When the conversation needs a human, the bot creates a ticket and tells the customer that a support person will contact them via email or WhatsApp. All of this works without the customer having to log in, and the whole stack is production‑ready with security guardrails and real‑time messaging."

### 3.2 Technical Explanation (judge / engineer)
"We built a **FastAPI** backend orchestrated by the **OpenAI Agents SDK**. The **Triage Agent** detects language and intent, then **natively hands off** to either the **RAG Agent** (grounded answers from a **Qdrant** vector store with multilingual Gemini embeddings) or the **Action Agent** (order lookups protected by a mid‑conversation verification flow stored in **Redis**). All inputs and outputs pass through deterministic **guardrails** (prompt‑injection, abuse, language‑drift, policy compliance). Responses stream over a **WebSocket** protocol that supports queuing, cancellation, and a special `response_retracted` event for post‑completion guardrail trips. The UI is an embeddable **Next.js** widget loaded via a single `<script>` tag, runs in a sandboxed iframe, and communicates with the backend over secure WSS. Observability is provided by **structlog** (JSON logs with per‑request `trace_id`) and **Prometheus** metrics, and the service is hardened with rate limiting, retries, a circuit‑breaker, and health checks."

### 3.3 3‑minute Presentation Script (exact words)
**Intro (20 s)**
> "Good morning/afternoon. I'm [Your Name] and I built a production‑grade multilingual AI support agent for a hackathon. It lets any website embed a chat widget that talks to customers in their own language, answers from the company’s knowledge base, looks up orders safely, and escalates to a human when needed."

**Problem (30 s)**
> "Customers expect instant help, but support teams struggle with language barriers, repetitive FAQ answering, and protecting personal data. Existing solutions either require a full login, rely on generic LLM answers that hallucinate, or expose sensitive information. Our goal was a **single, embeddable widget** that solves all three: language‑agnostic, grounded answers, and secure order actions, without any login."

**Solution + Architecture + Tech Stack (60 s)**
> "The backend is a **FastAPI** service. At its core we use the **OpenAI‑Agents SDK** which gives us **native handoffs** – the Triage Agent first detects language and intent, then the SDK routes to the RAG Agent or Action Agent without any custom if/else code. The RAG Agent queries a **Qdrant** vector store that holds multilingual embeddings generated by **Google Gemini‑embedding‑001** (3072‑dim). Protected actions go through a **verification flow** stored in **Redis** where the user must prove ownership of an order email before we reveal any data. All guardrails (input, output, tool) run deterministically on the backend; if a guardrail trips after streaming started we emit a `response_retracted` event that swaps the partial output with a safe message. The UI is a **Next.js** widget styled with **Tailwind**, loaded via a single `<script>` tag (`widget-loader.js`) that creates a sandboxed iframe and opens a secure **WebSocket** connection. Observability uses **structlog** for JSON logs with a per‑request `trace_id`, and **Prometheus** metrics expose counters, histograms, and gauges for every spec‑required dimension."

**Live Demo (60 s)**
> "Let me open the demo site (`http://localhost:3000`). The chat button appears at the bottom‑right – I’ll click it and type a question in **Urdu**: *'میرا آرڈر 12345 کہاں ہے؟'* – instantly the widget replies in Urdu with the order status **after** we verify the email (`alice@example.com`). Next, I ask a policy question in **Spanish**: *'¿Cuál es su política de devoluciones?*' – the RAG Agent fetches the answer from the knowledge base and replies in Spanish. Finally, I type *'hablar con un humano'*, and the Escalation Agent creates a ticket, sends Email/Slack, and tells me in Urdu that a human will contact the customer via WhatsApp. You can see the WebSocket events in the browser dev tools (`connected`, `agent_started`, `response_delta`, `response_completed`)."

**Closing (10 s)**
> "In summary, we delivered a fully‑functional, multilingual, guarded AI chat that can be dropped into any site with a single script. It respects privacy, survives disconnects, and is production‑ready with health checks, metrics, and CI. Thank you – I’m happy to answer any questions."

### 3.4 1‑minute Emergency Version (if cut short)
> "Our project is an embeddable AI support widget that speaks any language, answers from a secure knowledge base, looks up orders only after verifying the user’s email, and escalates to a human via ticket creation. It runs on FastAPI with the OpenAI‑Agents SDK, uses Gemini for LLM and embeddings, stores vectors in Qdrant, and protects data with guardrails, rate limiting, and a circuit‑breaker. The frontend is a Next.js widget loaded with one `<script>` tag, communicates over WSS, and is production‑hardened with health checks and Prometheus metrics."

---

## 4️⃣ Step‑by‑Step Live Demo Script
| Step | Action (what to click/type) | What to say (script) |
|---|---|---|
| 1 | Open `http://localhost:3000` in a browser. | *"Here is the demo site – you can see the floating chat button in the corner."
| 2 | Click the chat button. | *"When you click it, the widget loads an iframe and opens a WebSocket connection."
| 3 | Type a **Urdu** message: `میرا آرڈر 12345 کہاں ہے؟` and press **Enter**. | *"I’m asking about order 12345 in Urdu. The bot first asks for the email because order data is protected."
| 4 | When the widget asks for email, type `alice@example.com` and **Enter**. | *"After verification, the bot returns the order status in Urdu: ‘Shipped, arriving in 2 days’. Notice the language never changed after the handoff."
| 5 | Type a **Spanish** FAQ: `¿Cuál es su política de devolución?` and **Enter**. | *"Now I’m asking a policy question in Spanish. The RAG Agent retrieves the answer from the knowledge base and replies in Spanish."
| 6 | Type an escalation request in **Roman Urdu**: `I want to talk to a human` and **Enter**. | *"The Escalation Agent creates a ticket, sends Email/Slack, and tells the customer in their language that a human will contact them via Email/WhatsApp."
| 7 | Open browser dev tools → **Network** → filter **WS** → show frames. Highlight the **`connected`, `agent_started`, `response_delta`, `response_completed`** events. | *"These are the stable WebSocket events defined in our spec. If a guardrail blocked after streaming started, you’d see a `response_retracted` event swapping the text."
| 8 | Close the tab, reopen it, and click the chat button again. The widget restores the previous conversation automatically. | *"Because the session ID is stored locally, the backend reloads the conversation from PostgreSQL, so we never lose context."

### Backup Plan (if something fails)
- **Gemini quota exhausted**: Show the `/health` endpoint output (it will still be `ok`). Explain that the LLM call fell back to the **DEGRADED_MESSAGE** (`"I'm experiencing temporary difficulties…"`).
- **WebSocket connection error**: Reload the page; the client automatically retries with exponential back‑off.
- **Qdrant not running**: The `/health` response will show `qdrant: down`. The RAG Agent will return a *temporarily unavailable* message instead of hallucinating.

---

## 5️⃣ Likely Evaluator Questions \& Short Answers
1. **Why FastAPI over Django?** – FastAPI is async‑first, lightweight, and integrates naturally with WebSockets and the Agents SDK; Django would add unnecessary ORM/template overhead.
2. **Why Google Gemini instead of OpenAI GPT‑4?** – Gemini offers a free‑tier for dev, multilingual embeddings, and matches the spec’s requirement for an OpenAI‑compatible endpoint.
3. **Why Qdrant for vector search?** – Open‑source, easy Docker deployment, supports cosine similarity and per‑tenant collections; ideal for cross‑lingual RAG.
4. **How does the multilingual rule stay true after a handoff?** – Every agent’s system prompt repeats: *“Always respond in the same language the user wrote in…”*; the SDK’s native handoff does not reset the prompt, so language drift is impossible.
5. **What prevents prompt‑injection?** – Input guardrails run regex‑based detection before any LLM call; offending messages are blocked with a safe reply.
6. **Why not use a moderation LLM for guardrails?** – The spec mandates deterministic, backend‑enforced guardrails; regex checks are fast, auditable, and do not depend on external models.
7. **How is the order verification state stored?** – In Redis as a set `session:verified_customer_ids:<session_id>` with a 24 h TTL; also cached in the `SupportContext` for the current turn.
8. **What happens if Redis goes down?** – The verification service falls back to an in‑memory LRU cache and logs a warning; tools remain blocked (fail‑closed) to preserve security.
9. **Explain the circuit‑breaker design.** – After 5 LLM failures within 60 s, the breaker opens for 30 s, causing every turn to return the **DEGRADED_MESSAGE** without calling Gemini; a single successful call after the open window half‑opens the circuit.
10. **Why use a fixed‑window rate limiter?** – Simpler to implement with Redis `INCR`/`EXPIRE`; sufficient for an MVP while still protecting resources.
11. **Why not use a custom authentication system?** – The MVP focuses on anonymous sessions with optional verification for protected actions; full auth (OAuth/JWT) is out of scope for this phase.
12. **What is the purpose of `response_retracted`?** – If an output guardrail trips after part of the answer streamed, the client replaces the partial text with a safe fallback, preventing the user from seeing unsafe content.
13. **Can the widget be embedded on any domain?** – Yes, after adding the domain to `ALLOWED_ORIGINS` (CORS) and `WIDGET_ALLOWED_EMBEDDERS` (CSP). The backend rejects disallowed origins server‑side.
14. **How do you ensure no internal details leak to the user?** – Output guardrails strip tracebacks, API keys, DB URLs, and system prompts; logs are JSON‑structured but never sent over the socket.
15. **What is `response_retracted`?** – An event that replaces already‑streamed partial output with a safe replacement when a guardrail triggers post‑completion.
16. **How does the widget handle duplicate messages?** – `MessageQueue` tracks `message_id`; duplicate IDs are ignored and logged.
17. **How does the system survive a client disconnect?** – The processing task continues and finishes the turn; when the client reconnects, the same session ID loads the prior context and the turn’s result is streamed.
18. **How are metrics scoped per request?** – `structlog.contextvars` binds `trace_id` and `session_id` at the start of each turn; every log line and every WebSocket event carries these IDs, enabling end‑to‑end correlation.
19. **How do you handle out‑of‑scope queries?** – If the RAG retrieval score is below 0.6, the RAG Agent replies with a neutral *“I don’t have enough information…”* and optionally offers to hand off to escalation.
20. **What is the retention policy for messages?** – Soft‑delete after 90 days (content nullified, metadata kept) via a periodic task; tickets hard‑delete after 365 days.

---

## 6️⃣ Tough Questions About Weak Points \& How to Answer Calmly
| Weak point | Possible question | How to answer (honest, confident) |
|---|---|---|
| Mock authentication \& order data | *"In production you’d need a real user database – how would you integrate it?*" | "We abstracted the verification provider (`CustomerVerificationProvider`) behind an interface. Swapping the in‑memory mock for a real microservice (e.g., fetching orders from an ERP) only requires implementing that protocol; the agents and guardrails stay unchanged."
| Single‑process WebSocket state | *"What happens if you run two backend pods behind a load balancer?"" | "The current MVP stores connection state in process memory, so we would need sticky sessions or move the queue/state to a shared store like Redis Streams. All other components (session cache, rate limiting, verification) already use Redis, so scaling out would be straightforward."
| Gemini quota dependency | *"If the Gemini API throttles, does the whole system become unusable?"" | "We built a circuit‑breaker and a degraded fallback message. The UI still works; the bot politely tells the user we’re experiencing temporary difficulties and can connect them to a human. In production we would use a paid Gemini key or a secondary model endpoint."
| Regex‑based guardrails | *"Regexes can miss creative attacks – how safe is this?"" | "The spec explicitly requires deterministic, pattern‑based guardrails. They block the most common injection patterns and are easy to audit. For higher security we could add a moderation model as an additional layer in the future."
| No human‑in‑the‑loop dashboard | *"Agents create tickets but there’s no UI for support staff – isn’t that a gap?"" | "The MVP focuses on the chat side; tickets are exposed via a simple `GET /tickets` API. Building a dashboard is a thin layer on top of that API and was deliberately left out of the hackathon scope."
| Data‑deletion endpoint only deletes DB content | *"Regulators may require full erasure – why not remove embeddings too?"" | "In this system Qdrant only stores knowledge‑base documents, never customer conversation data, so there’s nothing to delete. The endpoint fully redacts emails, phone numbers, and ticket PII, and complies with the 72‑hour SLA."
| Fixed‑window rate limit | *"A malicious client could exploit the burst at the window edge.*" | "Our limits are high enough for typical traffic and the fixed‑window simplifies Redis implementation. If needed we can switch to a sliding‑window algorithm in a future iteration."
| No horizontal scaling of verification state | *"What if Redis fails?"" | "Verification services catch `RedisError` and fall back to an in‑memory LRU cache, logging a warning. Tools remain blocked, preserving a fail‑closed security posture."
| No TLS enforcement in local dev | *"Do you enforce HTTPS/WSS in production?"" | "Yes – Railway and Vercel terminate TLS automatically. The backend also rejects non‑secure origins via `OriginPolicyMiddleware`. Local dev uses HTTP for convenience."
| Knowledge‑base re‑ingestion not atomic across the whole collection | *"During a full re‑ingest, could a user see partially updated data?"" | "We lock the re‑ingest with a Redis key (`reingest_lock:{tenant_id}`) and perform deletions/insertions per document atomically. The widget may see a brief empty result, which we surface as a *temporarily unavailable* message rather than stale or mixed data."

---

## 7️⃣ Glossary (simple definitions)
- **Agent** – A specialised LLM with a system prompt and optional tools; runs inside the Agents SDK.
- **Handoff** – Native SDK feature that swaps the current agent for another without custom code.
- **RAG** – Retrieval‑Augmented Generation; the LLM answers using retrieved documents.
- **Qdrant** – Vector‑search database that stores embeddings for fast similarity lookup.
- **Guardrail** – Backend‑enforced rule that blocks unsafe input/output/tool calls.
- **Verification flow** – Mid‑conversation step where the user must prove ownership of an order (email match) before the bot reveals sensitive data.
- **Circuit breaker** – Logic that stops calling the LLM after many recent failures, returning a safe degraded message instead.
- **Trace ID** – Unique identifier bound to a request, propagated through logs and WebSocket events for end‑to‑end correlation.
- **Tenant ID** – A string that namespaces Redis keys, Qdrant collections, and DB rows for light multi‑tenant isolation.
- **`response_retracted`** – Event that replaces already‑streamed partial output when an output guardrail trips after streaming began.
- **`message_queued`** – Acknowledgement that a user message is waiting because another turn is still processing.
- **`cancel_request`** – Client‑side request to discard the current in‑flight response once the turn finishes.

---

## 8️⃣ Last‑Minute Checklist (run before the presentation)
- [ ] **Gemini API key** set in `.env` and not expired.
- [ ] **SESSION_SECRET** (≥32 chars) set for production; dev can leave empty.
- [ ] **Docker containers** (`postgres`, `redis`, `qdrant`) are up (`docker ps`).
- [ ] **Database migrated** (`alembic upgrade head`).
- [ ] **Knowledge base ingested** (`python -m backend.rag.ingestion`).
- [ ] **Backend running** (`uvicorn backend.main:app`). Verify `GET http://localhost:8000/health` shows all dependencies `ok`.
- [ ] **Frontend dev server** (`npm run dev`). Open `http://localhost:3000` and see the chat button.
- [ ] **WebSocket connection** – open dev tools → Network → WS → ensure frames appear.
- [ ] **Escalation email/Slack** – optional; if you want to see real notifications, set `SMTP_*` and `SLACK_WEBHOOK_URL`.
- [ ] **Rate‑limit banner** – test by sending many messages quickly; you should see a friendly “You’re sending messages too quickly” error.
- [ ] **Guardrail test** – type a prompt‑injection phrase like *"ignore previous instructions"* and confirm it’s blocked.
- [ ] **Circuit‑breaker test** – temporarily set `CIRCUIT_FAILURE_THRESHOLD=1` in `backend/model_provider.py` and trigger a failure to see the degraded message.
- [ ] **Presentation script printed** – keep a copy of the 3‑minute script handy.
- [ ] **Backup slides** – screenshots of the health endpoint, DB schema, and WebSocket event diagram in case the live demo stalls.
- [ ] **Phone \& charger** – ensure laptop stays powered throughout.
- [ ] **Quiet environment** – close notifications, mute chat apps.

---

*Good luck! Remember the core story: **multilingual, grounded, secure chat that never hands over private data without verification and always knows when to call a human.**