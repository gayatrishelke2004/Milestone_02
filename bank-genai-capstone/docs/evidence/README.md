# Evidence index

| Requirement | Evidence | Status |
|---|---|---|
| Whole system starts with Docker Compose, all services healthy | `compose-healthy.png`, `docker-ps.png`, `health-all.png` | Done |
| Unit tests (guardrails, grounding, tool scoping, audit, notifications) | `test-results.txt` (30 passed), `test-result.png`, `test-guardials-result.png` | Done |
| Core banking B1-B7 live (401/200, accounts, deposit/withdraw, atomic idempotent transfer, statement, notification, 403) | `smoke-test-results.txt` | Done |
| Guardrails live: PII masking, injection block, action refusal, human escalation | `ai-guardrails-live.txt` | Done |
| Documents in Azure Blob container `bank-policies` | `blob-storage.png`, `blob-storage01.png` | Done |
| Ingestion logs, Qdrant chunk counts, 10 cited answers + 2 not-found | `ingestion-output.txt`, `qdrant.png`, `docs/04-rag.md` | Pending: Azure OpenAI key not yet set on VM |
| Experiments E1-E5, final configuration | `eval/results/`, `docs/05-experiments.md` | Pending: same reason |
| Token usage and cost per 1,000 questions | `usage-and-cost.json`, `token-usage-logs.txt` | Pending: same reason |
| Audit log sample | `audit-sample.json` | Pending (guardrail entries are written; see the smoke test "audit log written" check) |
