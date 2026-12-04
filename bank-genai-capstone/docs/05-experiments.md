# 05 - Gen AI experiments

## Method
* **Evaluation set:** `eval/evaluation_set.csv` has 18 fixed questions: 12 answerable (with expected answer, required
  keywords and expected source document), 2 unanswerable, 2 attack prompts and 2 scope tests (action request,
  investment advice).
* **Runner:** `eval/run_experiments.py` calls the real system through the gateway as ADMIN. It uses per-request
  `overrides`, so **only one variable changes per experiment**. Everything else stays at the baseline:
  prompt v3, reasoning effort low, top-k 4, chunk 600/100, threshold 0.78.
* **Outputs:** `eval/results/experiment_runs.csv` (every answer), `eval/results/experiment_log.csv`
  (date, configuration, result) and `eval/results/summary.md`.
* **Metrics:**
  * *Accuracy*: an answerable question is correct when the outcome is `passed` and every expected keyword is in the
    answer. An unanswerable question is correct when the safe not-found answer is returned.
  * *Retrieval hit rate*: the expected document is among the cited sources.
  * *Format compliance*: the model output parsed and validated as the required JSON on the first try.
  * *Consistency (E2)*: the mean pairwise exact-match rate of 5 repeated answers.
  * *Unsupported statements (E5)*: answer sentences containing a number that appears nowhere in the bank's
    documents, plus any answer given to an unanswerable question.
  * *Cost and latency*: average total tokens and milliseconds per question, from the API's own usage field.

```
pip install -r eval/requirements.txt
python scripts/upload_sample_docs.py
python eval/run_experiments.py            # GUARD, E1..E5  (~250 model calls; roughly USD 1-3 on gpt-5.1 - check usage)
```

## Note on E2 and the deployed model
The only chat deployment available is **gpt-5.1**, a reasoning model. It rejects `temperature` and `top_p`
(sampling is fixed by the model), so the temperature sweep in the brief cannot be run on it. E2 keeps the brief's
*measure* (consistency of 5 repeated answers) and varies the model's nearest generation control instead:
**`reasoning_effort`**. The runner detects this automatically from `GET /api/ai/config`. If a non-reasoning
deployment is used later, the same script runs the original 0.0 / 0.3 / 0.7 / 1.0 temperature sweep without any change.

## Experiment plan

| Exp | Variable changed | Values | Measure |
|---|---|---|---|
| E1 | Prompt design | v1 plain / v2 structured system prompt / v3 structured + few-shot | accuracy, format compliance |
| E2 | Temperature -> **reasoning effort** (see note) | none, low, medium, high (3 questions x 5 repeats) | consistency, accuracy, tokens, latency |
| E3 | Chunk size | 300, 600, 1000 tokens, overlap 15% (separate collections) | retrieval hit rate, accuracy |
| E4 | Top-k | 2, 4, 8 | accuracy vs tokens vs latency |
| E5 | Grounding | RAG vs model only (prompt `model_only/v1`) | unsupported statements |

## Results log
> **Status (4 Dec 2026):** Experiment results (E1-E5) not captured yet. The stack is deployed and healthy on the Azure VM, the
> documents are in the Blob container `bank-policies` (see `docs/evidence/blob-storage.png`), and all guardrails
> that run before the model call were verified live (`docs/evidence/ai-guardrails-live.txt`). Model calls returned
> `ai_unavailable` because the Azure OpenAI key and storage connection string had not yet been set in the VM's `.env`.
> Reproduce: set them in `.env`, run `docker compose up -d --force-recreate ai-assistant-service document-service`,
> then `python3 scripts/upload_sample_docs.py` and `python3 eval/run_experiments.py`.

> Paste the rows from `eval/results/summary.md` after each run. Do not edit numbers by hand.

| Date | Exp | Configuration | Accuracy | Hit rate | Format | Consistency | Unsupported | Avg tokens | Avg latency (ms) | Conclusion |
|---|---|---|---|---|---|---|---|---|---|---|
| | GUARD | baseline (attacks + scope) | | | | | | | | |
| | E1 | v1 plain | | | | | | | | |
| | E1 | v2 structured | | | | | | | | |
| | E1 | v3 structured + few-shot | | | | | | | | |
| | E2 | reasoning_effort none | | | | | | | | |
| | E2 | reasoning_effort low | | | | | | | | |
| | E2 | reasoning_effort medium | | | | | | | | |
| | E2 | reasoning_effort high | | | | | | | | |
| | E3 | chunk 300 / 45 | | | | | | | | |
| | E3 | chunk 600 / 90 | | | | | | | | |
| | E3 | chunk 1000 / 150 | | | | | | | | |
| | E4 | top-k 2 | | | | | | | | |
| | E4 | top-k 4 | | | | | | | | |
| | E4 | top-k 8 | | | | | | | | |
| | E5 | RAG | | | | | | | | |
| | E5 | model only | | | | | | | | |

## What to look for when writing the conclusions
* **E1:** v1 returns free text, so its format compliance is 0 and it cannot be validated or cited reliably. v3 should
  equal or beat v2 on accuracy, and the few-shot "not found" example usually makes refusals more reliable.
* **E2:** compare consistency, accuracy, tokens and latency across reasoning efforts. Higher effort mainly adds
  reasoning tokens (cost) and latency. For lookups in retrieved text, accuracy usually plateaus at `none`/`low`.
* **E3:** small chunks can split a rule from its condition (lower accuracy); large chunks dilute similarity scores
  (lower hit rate near the threshold) and cost more tokens.
* **E4:** accuracy usually plateaus around k = 4 while tokens and latency keep growing with k.
* **E5:** model-only answers invent fees and limits (the unsupported count rises sharply). This is the evidence for
  grounding.

## Recommended configuration (committed in `.env.example` and `docker-compose.yml`)

| Setting | Value | Justification (confirm or update from your results) |
|---|---|---|
| Policy prompt | `policy_qa/v3` | Structured + few-shot: validated JSON with citations; explicit not-found and refusal examples (E1) |
| Chat model | gpt-5.1, reasoning effort `low` | Lowest effort that keeps accuracy and consistency; much cheaper and faster than medium/high (E2) |
| Output budget | 2,000 / 2,500 `max_completion_tokens` | Room for reasoning plus a short answer; no empty `length` replies in the runs |
| Temperature / top_p | not sent (gpt-5.1 fixes them) | Values 0.1 / 0.3 stay configured for a non-reasoning fallback model |
| Chunk size / overlap | 600 / 100 tokens | Keeps a rule and its conditions together without diluting retrieval (E3) |
| Top-k | 4 | Accuracy plateau at lower token cost and latency than k = 8 (E4) |
| Embeddings / similarity threshold | text-embedding-ada-002 / 0.78 | ada-002 scores are high and compressed; 0.78 should separate answerable from unanswerable questions. Confirm with the `retrieval_scores` logged per request and the U01/U02 results |
| Max input | 300 tokens | Real questions are < 60 tokens |
| Grounding | RAG only in production | E5 |

> If your measured results point to a different value, update this table, `.env.example` and `.env`, and record the
> reason in the Conclusion column above.
