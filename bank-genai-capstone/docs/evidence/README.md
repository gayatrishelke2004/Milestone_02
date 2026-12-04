# Evidence index

| Requirement | Evidence | Status |
|---|---|---|
| Whole system starts with Docker Compose, all services healthy | `compose-healthy.png`, `docker-ps.png`, `health-all.png` | Done |
| Unit tests (guardrails, grounding, tool scoping, audit, notifications) | `test-results.txt` (30 passed), `test-result.png`, `test-guardials-result.png` | Done |
| Live end-to-end smoke test (B1-B7 + AI) | `smoke-test-results.txt` (24/24), `smoke_test_result.png` | Done |
| D6 Blob container | `blob-storage.png`, `blob-storage01.png` | Done |
| D6 Ingestion logs | `ingestion-output.txt`, `ingestion-logs.txt` | Done |
| D6 Vector DB statistics (8 docs, 11 chunks, 1536 dims) | `vector-stats.json`, `qdrant.png`, `qdrant_bank_policies.png`, `qdrant_bank_policy_info.png` | Done |
| D6 Test Q&A with citations (12/14 correct, 2/2 not-found) | `docs/04-rag.md`, `eval/results/experiment_runs.csv`, `ai-demo.png`, `guardrails-output.png` | Done |
| D6 Live upload of a new document + answer only it can give; re-ingestion without duplicates | `demo-new-document-ingested.png`, `demo-new-document-answer.png`, `reingest-no-duplicates.png` | Done |
| D7 Experiments E1-E5 + final configuration | `eval/results/summary.md`, `experiment_log.csv`, `experiment_runs.csv`, `experiments-console.txt`, `docs/05-experiments.md`, `final-ai-config.json` | Done |
| D8 Guardrails live (masking, injection, scope, escalation) | `guardrails-input.png`, `ai-guardrails-live.txt` | Done |
| D8 Audit log sample (masked PII) | `audit-sample.json`, `audit-blocked-injection.png` | Done |
| 5.2 Token usage and cost per 1,000 questions (USD 2.00) | `usage-and-cost.json`, `token-usage-logs.txt` | Done |
| Fix found by evaluation (Q10 scope false positive), verified live | `q10-fix-verified.png` | Done |
