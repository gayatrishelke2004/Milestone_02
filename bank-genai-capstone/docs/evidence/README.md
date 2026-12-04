# Evidence index

| Requirement | Evidence | Status |
|---|---|---|
| Whole system starts with Docker Compose, all services healthy | `compose-healthy.png`, `docker-ps.png`, `health-all.png` | Done |
| Unit tests (guardrails, grounding, tool scoping, audit, notifications) | `test-results.txt` (30 passed), `test-result.png`, `test-guardials-result.png` | Done |
| Core banking B1-B7 live (401/200, accounts, deposit/withdraw, atomic idempotent transfer, statement, notification, 403) | `smoke-test-results.txt` | Done |
| Guardrails live: PII masking, injection block, action refusal, human escalation | `ai-guardrails-live.txt` | Done |
| Documents in Azure Blob container `bank-policies` | `blob-storage.png`, `blob-storage01.png` | Done |
| Ingestion logs, Qdrant chunk counts (8 docs, 11 chunks), cited answers + not-found | `ingestion-output.txt`, `ingestion-logs.txt`, `vector-stats.json`, `smoke-test-results.txt`, `docs/04-rag.md` | Done |
| Experiments E1-E5, final configuration | `eval/results/`, `experiments-console.txt`, `docs/05-experiments.md` | Done |
| Token usage and cost per 1,000 questions | `usage-and-cost.json`, `token-usage-logs.txt` | Done (files on VM) |
| Audit log sample | `audit-sample.json` | Done (file on VM) |
