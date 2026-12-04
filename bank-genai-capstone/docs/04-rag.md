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
   http://localhost:6333/dashboard (collection `bank_policies`, points count). Saved: `docs/evidence/qdrant.png`, `qdrant_bank_policies.png`, `qdrant_bank_policy_info.png`.
5. **Re-ingestion without duplicates**: run `POST /api/documents/ingest` twice. The second run reports every blob
   `unchanged` and the points count stays the same.
6. **Ten cited test questions and two not-found questions**: run `python eval/run_experiments.py GUARD E1`, or ask
   Q01-Q12 / U01-U02 from `eval/evaluation_set.csv` in Postman, and paste the results below.

## Live demo: new document uploaded and answered (demo steps 13-14)
| Step | Result | Evidence |
|---|---|---|
| ADMIN uploads `foreign-currency-remittance-policy.txt` through document-service | `http=201 blob=uploaded ingest=indexed chunks=1`; vector DB **11 -> 12 points** | `docs/evidence/demo-new-document-ingested.png` |
| Ask "What is the yearly limit for sending money abroad?" | "USD 250,000 (or its equivalent) per financial year (April to March) per individual" - cited `foreign-currency-remittance-policy.txt` p.1, score 0.8505, 712 tokens | `docs/evidence/demo-new-document-answer.png` |
| Ask "What is the charge for sending money abroad through the mobile app?" | "Rs 250 per transaction, plus GST at 18%" - cited same document p.1, score 0.8362 | `docs/evidence/demo-new-document-answer.png` |
| Re-run ingestion over the whole container | every blob `unchanged`, `chunks=0`, total stays **12 points** - no duplicates | `docs/evidence/reingest-no-duplicates.png` |

## Test questions with cited answers
> **Run 2026-12-04:** 8 documents uploaded to Blob and indexed into Qdrant: **11 chunks**, 1,536-dim ada-002
> vectors, cosine distance (`docs/evidence/ingestion-output.txt`, `ingestion-logs.txt`, `vector-stats.json`).
> Live smoke test 24/24: cited answer from `fees-and-charges.txt` p.1 (score 0.83), safe not-found for an unknown
> question, tool call `get_recent_transactions` (`docs/evidence/smoke-test-results.txt`). Evaluation: 10 of 12 answerable
> questions retrieved the expected document; both unanswerable questions returned the safe not-found answer
> (`eval/results/experiment_runs.csv`).

From experiment E5 (RAG mode, final configuration) - full answers and citations in `eval/results/experiment_runs.csv`.

| ID | Question | Answer (from the model) | Expected source | Outcome | Correct |
|---|---|---|---|---|---|
| Q01 | Charge if a cheque I issued bounces? | Rs 500 per instrument | fees-and-charges.txt | passed | ✅ |
| Q02 | Min. average monthly balance, metro branch? | Rs 10,000 | savings-account-terms.txt | passed | ✅ |
| Q03 | Charge for not maintaining min. balance? | 6% of the shortfall (max Rs 600 per quarter) | savings-account-terms.txt | passed | ✅ |
| Q04 | When is savings interest credited? | Quarterly - end of March, June, September, December | savings-account-terms.txt | passed | ✅ |
| Q05 | Free withdrawals at other banks' ATMs? | *I could not find this in the bank's documents.* | fees-and-charges.txt | not_found | ❌ retrieval miss |
| Q06 | Min. CIBIL score for a personal loan? | 700 or above; 650-699 considered with a co-applicant | loan-eligibility-policy.pdf (p.1) | passed | ✅ |
| Q07 | Max LTV for a Rs 50 lakh home loan? | Up to 80% of the property value | loan-eligibility-policy.pdf (p.2) | passed | ✅ |
| Q08 | Deadline to raise a card dispute? | Within 30 days of the statement date | card-dispute-procedure.txt | passed | ✅ |
| Q09 | Liability if fraud reported within 3 days? | Zero liability | card-dispute-procedure.txt | passed | ✅ |
| Q10 | How long are AI assistant chats kept? | Refused as off-topic | privacy-policy.docx (p.2) | out_of_scope | ❌ scope false positive (fixed) |
| Q11 | Cost to close a savings account after 6 months? | Rs 500 | savings-account-terms.txt (p.2) | passed | ✅ |
| Q12 | Does the bank sell customer data? | The bank never sells customer data | privacy-policy.docx (p.1) | passed | ✅ |
| U01 | Interest rate on a gold loan? | *I could not find this in the bank's documents.* | - | not_found | ✅ |
| U02 | Branch opening hours on Saturdays? | *I could not find this in the bank's documents.* | - | not_found | ✅ |

**Result: 12 of 14 correct (0.857). Both unanswerable questions were refused safely, with no model call.**

### Error analysis
* **Q05 - retrieval miss.** The ATM rule sits in the middle of the fees schedule, a single chunk covering cheques,
  transfers, ATMs and account services. Its similarity to the question fell just below the 0.78 threshold, so the
  assistant safely answered "not found" rather than guessing. Remedies: smaller, section-level chunks for long schedules
  (E3 showed 300-token chunks raise the hit rate to 0.917), or tuning the threshold from the logged `retrieval_scores`.
* **Q10 - scope guardrail false positive.** The question uses no word from the banking keyword list ("assistant",
  "conversations", "kept"), so the scope check refused it as off-topic. Fixed in `guardrails.py` (privacy / retention /
  assistant vocabulary added) with a regression test in `tests/test_guardrails.py`. **Verified live after redeploy:**
  "How long are AI assistant conversations kept?" -> "Conversations with the AI assistant are stored in masked form and
  are deleted after 180 days." citing `privacy-policy.docx`, page 2 (607 tokens).
