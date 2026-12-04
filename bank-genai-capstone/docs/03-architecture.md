# 03 - Architecture

## 1. Overview
The prototype is a retail-bank platform made of **eight Python FastAPI microservices**, each with its own codebase
(`services/<name>/`), its own Dockerfile and its own data store. There is **no shared database**. Clients
(Postman or a browser) reach the system only through the **API gateway** on port 8080. The whole system, including
four PostgreSQL databases, RabbitMQ and Qdrant, starts with `docker compose up --build`.

Azure is used for exactly two things:
* **Azure OpenAI**: one chat deployment (`gpt-5.1`, a reasoning model) and one embedding deployment (`text-embedding-ada-002`).
* **Azure Blob Storage**: container `bank-policies`, the only store of source documents for RAG.

## 2. Service diagram

![System architecture](images/01-system-architecture.png)

Mermaid version (renders on GitHub):

```mermaid
flowchart TB
    client[Client: Postman / smoke test] -->|HTTPS JSON + JWT| gw[api-gateway :8080<br/>routing, JWT check, rate limit,<br/>correlation ID]
    gw -->|POST /validate| auth[auth-service]
    gw --> cust[customer-service]
    gw --> acct[account-service]
    gw --> txn[transaction-service]
    gw --> notif[notification-service]
    gw --> doc[document-service]
    gw --> ai[ai-assistant-service]

    auth --- authdb[(PostgreSQL auth_db)]
    cust --- custdb[(PostgreSQL customer_db)]
    acct --- acctdb[(PostgreSQL account_db)]
    txn --- txndb[(PostgreSQL transaction_db)]
    notif --- notifdb[(SQLite notifications.db)]
    doc --- blob[(Azure Blob<br/>bank-policies)]
    ai --- qdrant[(Qdrant vectors)]
    ai --- auditdb[(SQLite audit.db)]
    ai --> aoai[Azure OpenAI<br/>chat + embeddings]
    ai -->|read blobs for ingestion| blob

    acct -->|REST: profile exists?| cust
    txn -->|REST: postings / transfers| acct
    ai -->|REST: tool get_recent_transactions| txn
    ai -->|REST: list my accounts| acct
    doc -->|REST: ingest blob| ai

    auth -->|user.login| mq{{RabbitMQ<br/>queue bank.events}}
    txn -->|transfer.completed| mq
    mq --> notif
```

## 3. Data ownership

| Service | Responsibility | Owns (data store) | Key tables / objects |
|---|---|---|---|
| api-gateway | Single entry point, routing, token validation (calls auth-service), rate limit (120/min per user or IP), blocks `/internal/*` | none | in-memory rate-limit window |
| auth-service | Register, login, JWT (HS256, 8 h) issue + `/validate`, roles CUSTOMER / ADMIN. ADMIN is seeded from env, never self-registered | PostgreSQL `auth_db` | `users(id, email, password_hash bcrypt, role)` |
| customer-service | Customer profile and KYC status (PENDING / VERIFIED / REJECTED, ADMIN changes it) | PostgreSQL `customer_db` | `customers(user_id, full_name, phone, address, kyc_status)` |
| account-service | Open SAVINGS / CURRENT account (12-digit number, balance 0), list, view balance; the **only** writer of balances | PostgreSQL `account_db` | `accounts`, `postings(request_id UNIQUE)` |
| transaction-service | Deposit, withdraw, transfer (idempotent), statement with date filter and running balance, recent transactions | PostgreSQL `transaction_db` | `operations(request_id UNIQUE, status)`, `entries(account_id, type, amount, balance_after)` |
| notification-service | Consumes `transfer.completed` and `user.login`, records in-app notifications (sender and receiver), de-duplicates redeliveries | SQLite file on a volume | `notifications(event_key UNIQUE, user_id, message)` |
| document-service | ADMIN-only upload (PDF/DOCX/TXT), list, fetch; metadata (sha256, uploader, upload date) stored as blob metadata | **Azure Blob** `bank-policies` | blobs |
| ai-assistant-service | `/ai/chat`, RAG ingestion + retrieval, versioned prompts, guardrails, function calling, audit log, usage/cost | **Qdrant** + **SQLite audit** | collection `bank_policies`, table `audit` |

Services never read another service's database. When they need someone else's data they call that service's REST API.
Internal endpoints (`/internal/...`) need the shared `X-Internal-Key` header, and the gateway refuses to route them.

## 4. Inter-service rules (how they are met)
* **Synchronous REST with timeouts and clear errors.** Every outbound call goes through `common.call_service`
  (httpx, 5 s timeout by default). A timeout becomes **504** and an unreachable service becomes **503**, so the
  caller gets a readable message instead of a hang.
* **Structured JSON errors everywhere.** Each service returns the same error shape:
  `{"error": {"code": "FORBIDDEN", "message": "...", "status": 403, "details": null, "correlation_id": "..."}}`.
  This includes validation errors (422) and unexpected crashes (500).
* **`/health` on every service.** It is used by Docker health checks. `GET /health/all` on the gateway aggregates
  them for the demo.
* **Correlation ID.** The gateway reads `X-Correlation-ID` or creates one. Every service logs it in each JSON log
  line, forwards it on outbound REST calls, puts it in RabbitMQ message headers, returns it in the response header,
  and the AI service writes it to the audit log. One `docker compose logs | grep <id>` shows the whole path of a
  request.

## 5. Core banking flows

**Transfer (B4) - atomic and idempotent**
1. The client sends `POST /api/transactions/transfer` with a client-generated `request_id` (or `Idempotency-Key`
   header).
2. transaction-service inserts `operations(request_id UNIQUE, PENDING)`. If the ID already exists:
   `COMPLETED` -> the stored result is returned with `idempotent_replay: true`; `FAILED` -> the same error is returned.
3. transaction-service calls account-service `POST /internal/transfers`. account-service locks both account rows
   (`SELECT ... FOR UPDATE`, in fixed ID order to avoid deadlocks), checks ownership and funds, debits and credits,
   and inserts `postings(request_id UNIQUE)`, all in **one database commit**. So the debit and credit are atomic, and
   a replayed or concurrent duplicate can never apply twice: the unique key rolls back the second attempt.
4. transaction-service writes two statement entries (TRANSFER_OUT / TRANSFER_IN, each with `balance_after`), marks
   the operation COMPLETED and **publishes `transfer.completed`** to RabbitMQ without waiting for any consumer.
   If the broker is down, an outbox loop re-publishes every 10 s.
5. If account-service times out, the operation stays PENDING. Retrying with the same `request_id` is safe because
   both services are idempotent on that key.

**Statement (B5).** `GET /api/transactions/statement/{account_id}?from_date=&to_date=` returns entries newest
first, each with `running_balance`. Ownership is checked with account-service first.

**Access control (B7).** Every resource query is scoped to the JWT subject. Reading another customer's account,
balance or statement returns **403**. The AI tool is scoped the same way.

## 6. Event flow

![Transfer and event flow](images/04-transfer-event-flow.png)

```mermaid
sequenceDiagram
    participant T as transaction-service
    participant A as auth-service
    participant Q as RabbitMQ (bank.events)
    participant N as notification-service
    A->>Q: user.login {user_id} + correlation_id header
    T->>Q: transfer.completed {request_id, user_id, to_user_id, amount}
    Note over T: API has already returned 200 - it never waits for N
    Q-->>N: deliver (durable queue, manual ack)
    N->>N: build notifications (sender + receiver), insert with UNIQUE event_key
    N-->>Q: ack (duplicates ignored, bad messages nacked)
```

## 7. AI flow

### 7.1 Ingestion (Azure Blob -> Qdrant)

![RAG ingestion pipeline](images/03-rag-ingestion.png)
```mermaid
sequenceDiagram
    participant Admin
    participant D as document-service
    participant B as Azure Blob (bank-policies)
    participant AI as ai-assistant-service
    participant E as Azure OpenAI embeddings
    participant V as Qdrant
    Admin->>D: POST /api/documents (file, ADMIN JWT)
    D->>B: upload blob (metadata: sha256, uploaded_by, uploaded_at)
    D->>AI: POST /internal/ingest {blob_path}
    AI->>B: get properties (ETag) + download
    AI->>V: indexed ETag for blob_path? same -> skip (unchanged)
    AI->>AI: extract text per page (PDF pypdf, DOCX python-docx, TXT) -> chunk 600 tokens, overlap 100
    AI->>E: embed chunks (batches of 16)
    AI->>V: delete old points of this blob, upsert new points (id = uuid5(blob_path, chunk_index))
    Note over V: payload: document_name, blob_path, page, chunk_id, upload_date, etag, text
```
Re-ingestion never duplicates chunks. Unchanged blobs (same ETag) are skipped. A changed blob has its old points
deleted before the new ones are written, and point IDs are deterministic.

### 7.2 Question answering (`POST /api/ai/chat`)

![AI request flow](images/02-ai-query-flow.png)
```mermaid
flowchart LR
    q[question] --> rl{per-user<br/>rate limit} --> sz{size limit<br/>300 tokens} --> pii[mask PII] --> inj{injection?}
    inj -- yes --> blk[block + audit]
    inj -- no --> hum{asks for human?} -- yes --> esc[escalation + audit]
    hum -- no --> sc{scope check} -- action/advice/off-topic --> ref[refuse + audit]
    sc -- ok --> intent{my transactions?}
    intent -- no --> rag[embed -> top-k Qdrant -> threshold]
    rag -- nothing passes --> nf[I could not find this ... - no model call]
    rag -- chunks --> gen[prompt template policy_qa/v3 -> chat JSON] --> val[validate JSON + citations] --> out
    intent -- yes --> tools[transaction_explain/v1 + tool get_recent_transactions] --> own{account owned?}
    own -- no --> deny[tool returns access denied]
    own -- yes --> ts[transaction-service with caller's JWT] --> gen2[chat explains] --> out
    out[mask output PII, disclaimer, low-confidence escalation, audit log]
```

### 7.3 Function calling for transaction explanations
1. The service loads the caller's accounts (account-service, using the caller's own JWT) and puts only their IDs and
   types into the prompt.
2. The model calls `get_recent_transactions(account_id, limit)`.
3. The service checks `account_id` against the caller's accounts. If it is not theirs, the tool returns
   `Access denied` and the call is logged. Otherwise it calls transaction-service **with the caller's token**, so
   ownership is enforced a second time there.
4. The tool result (dates, types, amounts, running balance; descriptions PII-masked) goes back to the model, which
   returns `{answer, confidence}`.

## 8. Deployment
* One `Dockerfile` per service (python:3.12-slim). The AI image pre-downloads the tokenizer files.
* `docker-compose.yml` starts 4 PostgreSQL + RabbitMQ + Qdrant + 8 services. Every container has a health check;
  `depends_on: condition: service_healthy` orders start-up (databases -> auth/customer -> account -> transaction ->
  gateway).
* Configuration comes only from environment variables (`.env`, git-ignored; `.env.example` has placeholders).
  `docker compose` refuses to start if `JWT_SECRET`, `INTERNAL_API_KEY`, `POSTGRES_PASSWORD` or `ADMIN_PASSWORD`
  are missing.
* Prompts are mounted read-only from `./prompts`, so a new prompt version needs no rebuild.

## 9. Design decisions and trade-offs
* **Balances owned by account-service; ledger owned by transaction-service.** This keeps a single writer for money
  and still gives transaction-service its own data. Atomicity comes from the single-database transfer in
  account-service, so no distributed transaction or saga is needed for the prototype.
* **RabbitMQ over an in-process queue**, so notifications survive restarts and really decouple services.
* **Qdrant** runs locally in a container (allowed by the brief), and the ai-assistant-service owns it. Ingestion
  lives with the vector store; document-service owns only the Blob container.
* **Shared JWT secret** lets every service verify tokens itself (defence in depth), while the gateway also asks
  auth-service. In production this would be an asymmetric key (RS256/JWKS) with an identity provider.
* **Shared helper code** (`common.py`) is *copied* into each service rather than imported from a shared package,
  so each codebase stays independently buildable.
