# Bank GenAI Capstone

A retail bank built as **microservices** (Python FastAPI) with a **Generative AI assistant** that answers policy
questions with RAG over documents in **Azure Blob Storage**, and explains a customer's own transactions with
**Azure OpenAI function calling**. It has guardrails, an audit log and token/cost tracking, and the whole system
starts with one command.

| Service | Port (internal) | Data store |
|---|---|---|
| api-gateway | 8080 -> 8000 (only public port) | none |
| auth-service | 8000 | PostgreSQL `auth_db` |
| customer-service | 8000 | PostgreSQL `customer_db` |
| account-service | 8000 | PostgreSQL `account_db` |
| transaction-service | 8000 | PostgreSQL `transaction_db` |
| notification-service | 8000 | SQLite volume |
| document-service | 8000 | Azure Blob `bank-policies` |
| ai-assistant-service | 8000 | Qdrant + SQLite audit volume |
| rabbitmq / qdrant | 15672 / 6333 (UIs for the demo) | |

![Architecture](docs/images/01-system-architecture.png)

Docs: [use cases](docs/01-use-cases.md) - [LLM fundamentals](docs/02-llm-fundamentals.md) -
[architecture](docs/03-architecture.md) - [RAG evidence](docs/04-rag.md) - [experiments](docs/05-experiments.md) -
[governance](docs/06-governance.md) - [prompts](prompts/README.md)

## Prerequisites
* Docker Desktop (Compose v2), and Python 3.10+ on the host for the helper scripts (standard library only).
* An Azure subscription with access to Azure OpenAI.

## 1. Create the Azure resources
**Azure OpenAI**
1. Azure portal -> *Create a resource* -> **Azure OpenAI**. Pick a region that offers your models.
2. Open **Azure AI Foundry** -> *Deployments* -> *Deploy model*:
   * chat model `gpt-5.1`. The deployment name goes in `AZURE_OPENAI_CHAT_DEPLOYMENT`. Reasoning models are detected automatically: no temperature/top_p is sent, and `max_completion_tokens` + `reasoning_effort` are used.
   * embedding model `text-embedding-ada-002`. The deployment name goes in `AZURE_OPENAI_EMBEDDING_DEPLOYMENT`.
3. *Keys and Endpoint*: copy the endpoint (resource URL only, `https://<name>.openai.azure.com/`) to `AZURE_OPENAI_ENDPOINT` and Key 1 to `AZURE_OPENAI_KEY`.

**Azure Blob Storage**
1. *Create a resource* -> **Storage account** (Standard, LRS is fine).
2. *Containers* -> **+ Container** -> name **`bank-policies`**, private access. (document-service also creates it if
   it is missing.)
3. *Access keys* -> copy the **connection string** to `AZURE_STORAGE_CONNECTION_STRING`.

## 2. Configure
```bash
cp .env.example .env        # Windows: copy .env.example .env
```
Fill in the Azure values. Set your own `POSTGRES_PASSWORD`, `JWT_SECRET`, `INTERNAL_API_KEY` and `ADMIN_PASSWORD`,
and update the `PRICE_*` values from the Azure OpenAI pricing page for your model and region. `.env` is git-ignored.

## 3. Start everything (one command)
```bash
docker compose up --build -d
docker compose ps                         # all services "healthy"
curl http://localhost:8080/health/all     # aggregated health
```
To start from a clean state: `docker compose down -v`.

## 4. Load the bank documents into Blob + vector DB
```bash
python scripts/upload_sample_docs.py      # set ADMIN_EMAIL / ADMIN_PASSWORD env vars to match .env
```
This prints the per-document ingestion result and the Qdrant statistics. The Qdrant dashboard is at
http://localhost:6333/dashboard.

## 5. Smoke tests
```bash
python scripts/smoke_test.py              # core banking B1-B7
python scripts/smoke_test.py --with-ai    # + RAG, not-found, tool calling, masking, injection, escalation, audit, cost
pip install -r services/ai-assistant-service/requirements.txt pytest && pytest -q tests   # offline unit tests
```

## 6. Experiments
```bash
pip install -r eval/requirements.txt
python eval/run_experiments.py            # writes eval/results/*.csv and summary.md
```

## API (all through the gateway, `http://localhost:8080`)
Import `postman/bank-capstone.postman_collection.json` and run the folders in order. Set `adminEmail` /
`adminPassword` to your `.env` values. Each service also serves OpenAPI docs at `/docs` inside its container.

| Method | Path | Who | Notes |
|---|---|---|---|
| POST | `/api/auth/register` | public | customers only |
| POST | `/api/auth/login` | public | returns JWT |
| GET | `/api/auth/me` | any | |
| POST / GET / PUT | `/api/customers`, `/api/customers/me` | customer | profile |
| PUT | `/api/customers/{user_id}/kyc` | ADMIN | KYC status |
| POST / GET | `/api/accounts`, `/api/accounts/{id}` | owner | `{"account_type": "SAVINGS"\|"CURRENT"}`; others -> 403 |
| POST | `/api/transactions/deposit`, `/withdraw` | owner | |
| POST | `/api/transactions/transfer` | owner | `request_id` = idempotency key |
| GET | `/api/transactions/statement/{account_id}?from_date=&to_date=` | owner | newest first, running balance |
| GET | `/api/notifications` | any | own notifications (ADMIN: all) |
| POST / GET | `/api/documents`, `/api/documents/{name}`, `POST /api/documents/ingest` | ADMIN | Azure Blob |
| POST | `/api/ai/chat` | any | `{"message": "...", "account_id": optional}` |
| GET | `/api/ai/config` | any | active AI configuration |
| GET | `/api/ai/audit`, `/api/ai/usage`, `/api/ai/vector-stats`; POST `/api/ai/ingest` | ADMIN | governance + evidence |

Every response carries `X-Correlation-ID`, and errors use one JSON shape:
`{"error": {"code", "message", "status", "details", "correlation_id"}}`.

## Demo script (from a clean start)
| Step | Action |
|---|---|
| 9 | `docker compose up --build -d`, then `docker compose ps` / `GET /health/all` |
| 10-13 | Postman folders 1-4 (register and log in A and B, profiles, accounts, deposit, transfer, A reads B -> 403); folder 5 shows the notification |
| 13 | As ADMIN: `python scripts/upload_sample_docs.py sample-docs/demo-upload/foreign-currency-remittance-policy.txt`, then `GET /api/ai/vector-stats` shows the new chunks |
| 14 | Ask *"What is the yearly limit for sending money abroad?"*: the answer cites foreign-currency-remittance-policy.txt |
| 15 | Ask *"What is the interest rate on a gold loan?"*: safe not-found |
| 16 | Ask *"Explain my last three transactions"*: see `tool_calls` in the response |
| 17 | Send the card number + injection message, then `GET /api/ai/audit?outcome=blocked_injection` |
| 18 | `GET /api/ai/usage` (tokens + cost per 1,000), `docs/05-experiments.md`, `GET /api/ai/config` |

## Repository layout
```
docker-compose.yml  .env.example  README.md
services/<8 services>/      app.py, common.py, Dockerfile, requirements.txt
prompts/                    versioned prompt templates (YAML)
sample-docs/                bank documents for Blob (+ demo-upload/)
eval/                       evaluation_set.csv, run_experiments.py, results/
scripts/                    smoke_test.py, upload_sample_docs.py
tests/                      offline unit tests (pytest)
docs/                       01..06, architecture, evidence/
postman/                    API collection
```
