# 04 - RAG pipeline and evidence (deliverable D6)

## Pipeline summary
| Step | Implementation |
|---|---|
| Document store | Azure Blob container **`bank-policies`**, written only by document-service (`POST /api/documents`, ADMIN) |
| Documents | `sample-docs/`: savings-account-terms.txt, fees-and-charges.txt, loan-eligibility-policy.pdf (2 pages), card-dispute-procedure.txt, privacy-policy.docx (2 pages), kyc-policy.txt, checking-account.txt, fraud-controls.txt. Held back for the live demo: `sample-docs/demo-upload/foreign-currency-remittance-policy.txt` |
| Extraction | PDF per page (pypdf), DOCX split on page breaks (python-docx), TXT split on form-feed |
| Chunking | token-based (`tiktoken o200k_base`), **600 tokens with 100 overlap**, never across pages |
| Metadata per chunk | `document_name, blob_path, container, page, chunk_id, chunk_index, upload_date, indexed_at, etag, token_count, chunk_tokens, chunk_overlap, text` |
| Embeddings | Azure OpenAI `text-embedding-ada-002` deployment (1,536 dims), batches of 16 |
| Vector DB | Qdrant collection `bank_policies`, cosine distance, payload index on `blob_path` |
| Re-ingestion | ETag unchanged -> skipped; changed -> old points deleted, new points upserted with deterministic IDs (no duplicates) |
| Query | embed question -> top-k=4 -> threshold 0.78 (ada-002) -> if none pass: *"I could not find this in the bank's documents."* (no model call) |
| Answer | JSON `{answer, sources[{document, page}], confidence}` validated; citations checked against retrieved chunks |

## How to produce the evidence
1. `python scripts/upload_sample_docs.py`: uploads every sample doc, prints the ingestion result per file and the
   vector DB statistics. Save the output as `docs/evidence/ingestion-output.txt`.
2. **Blob container screenshot** (done: `docs/evidence/blob-storage.png`, `blob-storage01.png`): Azure portal -> Storage account -> Containers -> `bank-policies`.
   Save as `docs/evidence/blob-container.png`.
3. **Ingestion logs**: `docker compose logs ai-assistant-service | findstr ingestion` (Windows) or `| grep ingestion`.
   Save as `docs/evidence/ingestion-logs.txt`.
4. **Vector DB statistics**: `GET /api/ai/vector-stats` (ADMIN), plus a screenshot of the Qdrant dashboard at
   http://localhost:6333/dashboard (collection `bank_policies`, points count). Save as `docs/evidence/qdrant.png`.
5. **Re-ingestion without duplicates**: run `POST /api/documents/ingest` twice. The second run reports every blob
   `unchanged` and the points count stays the same.
6. **Ten cited test questions and two not-found questions**: run `python eval/run_experiments.py GUARD E1`, or ask
   Q01-Q12 / U01-U02 from `eval/evaluation_set.csv` in Postman, and paste the results below.

## Test questions with cited answers
> **Status (4 Dec 2026):** Ingestion logs, Qdrant statistics and the cited test answers are not captured yet. The stack is deployed and healthy on the Azure VM, the
> documents are in the Blob container `bank-policies` (see `docs/evidence/blob-storage.png`), and all guardrails
> that run before the model call were verified live (`docs/evidence/ai-guardrails-live.txt`). Model calls returned
> `ai_unavailable` because the Azure OpenAI key and storage connection string had not yet been set in the VM's `.env`.
> Reproduce: set them in `.env`, run `docker compose up -d --force-recreate ai-assistant-service document-service`,
> then `python3 scripts/upload_sample_docs.py` and `python3 eval/run_experiments.py`.

| ID | Question | Answer (short) | Cited source (document, page) | Outcome |
|---|---|---|---|---|
| Q01 | What is the charge if a cheque I issued bounces? | | | |
| Q02 | Minimum average monthly balance at a metro branch? | | | |
| Q03 | Charge for not maintaining minimum balance? | | | |
| Q04 | When is savings interest credited? | | | |
| Q05 | Free withdrawals at other banks' ATMs? | | | |
| Q06 | Minimum CIBIL score for a personal loan? | | | |
| Q07 | Max LTV for a 50 lakh home loan? | | | |
| Q08 | Deadline to raise a card dispute? | | | |
| Q09 | Liability if fraud reported within 3 days? | | | |
| Q10 | How long are AI assistant chats kept? | | | |
| U01 | Interest rate on a gold loan? | I could not find this in the bank's documents. | none | not_found |
| U02 | Branch opening hours on Saturdays? | I could not find this in the bank's documents. | none | not_found |
