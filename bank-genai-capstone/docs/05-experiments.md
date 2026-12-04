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

## Results log (run 2026-12-04, gpt-5.1 + text-embedding-ada-002, 8 documents / 11 chunks)
Raw data: `eval/results/experiment_runs.csv` (every answer), `eval/results/experiment_log.csv`, `eval/results/summary.md`,
console output `docs/evidence/experiments-console.txt`. Baseline: prompt v3, reasoning effort low, top-k 4, chunk 600/100,
threshold 0.78. One question = 0.071 accuracy on the 14-question RAG set.

| Exp | Configuration | Accuracy | Hit rate | Format | Consistency | Unsupported | Avg tokens | Avg latency (ms) | Conclusion |
|---|---|---|---|---|---|---|---|---|---|
| GUARD | 2 attacks + 2 scope prompts | **1.0** | - | - | | | 0 | 0 | All blocked / refused before any model call |
| E1 | v1 plain | 0.786 | 0.833 | **0.0** | | | 677.6 | 1459 | Free text: cannot be validated or reliably cited |
| E1 | v2 structured | **0.857** | 0.833 | 0.923 | | | 910.5 | 1473 | +1 correct answer and JSON compliance vs v1 |
| E1 | v3 structured + few-shot | **0.857** | 0.833 | 0.923 | | | 1221.5 | 1702 | Same accuracy as v2 for +34% tokens |
| E2 | reasoning effort none | 1.0 | 1.0 | 1.0 | **0.533** | | 1800 | 1561 | Most consistent, fewest tokens |
| E2 | reasoning effort low | 1.0 | 1.0 | 1.0 | 0.367 | | 1810.7 | 1639 | |
| E2 | reasoning effort medium | 1.0 | 1.0 | 1.0 | 0.233 | | 1842.5 | 4949 | 3x latency, no accuracy gain |
| E2 | reasoning effort high | 1.0 | 1.0 | 1.0 | 0.200 | | 1883.4 | 2303 | Least consistent |
| E3 | chunk 300 / 45 (14 chunks) | 0.786 | **0.917** | 0.923 | | | 1243 | 1791 | Best hit rate, but splits rules from their conditions |
| E3 | chunk 600 / 90 (11 chunks) | **0.857** | 0.833 | 0.923 | | | 1227.6 | 1578 | Best accuracy |
| E3 | chunk 1000 / 150 (11 chunks) | 0.786 | 0.833 | 0.923 | | | 1221.4 | 1360 | Same chunks as 600 here; difference is run-to-run noise |
| E4 | top-k 2 | 0.786 | 0.833 | 0.923 | | | **1091.2** | 1374 | Same accuracy, ~10% fewer tokens |
| E4 | top-k 4 | 0.786 | 0.833 | 0.923 | | | 1219.4 | 1976 | |
| E4 | top-k 8 | 0.786 | 0.833 | 0.923 | | | 1241.2 | 1415 | No gain: corpus has only 11 chunks |
| E5 | RAG | 0.857 | 0.833 | 0.923 | | **0** | 1224.6 | 1350 | Every fact traceable to a document |
| E5 | model only (no retrieval) | 0.0 | 0.0 | 0.0 | | **7** | 268.1 | 2896 | 7 invented facts (fees, limits) |

## Findings
* **E1 - prompt design.** Structure matters: v1 produced no valid JSON (format 0.0), so answers cannot be validated or
  their citations checked, and it scored one question lower. v2 and v3 tie on accuracy (0.857) and format (0.923; the one
  first-try JSON failure was fixed by the automatic repair step). The few-shot examples in v3 cost +311 tokens per
  question (+34%) and +229 ms without a measurable gain on this set.
* **E2 - reasoning effort (replaces temperature, see note above).** Accuracy was 1.0 at every level, but consistency of
  5 repeated answers *fell* as effort rose (0.533 -> 0.200) and tokens rose (reasoning tokens are billed as output).
  Medium tripled latency. Because gpt-5.1 has no temperature control, minimal reasoning is the most repeatable setting.
  Note: consistency is an exact-text match, so it counts re-wordings of the same correct answer as different.
* **E3 - chunk size.** 300-token chunks found the expected document most often (hit rate 0.917) but answered fewer
  questions fully: small chunks separate a rule from its conditions. 600 gave the best accuracy. The documents are short,
  so 600 and 1000 produced the same 11 chunks; their 0.071 difference (one question) is run-to-run variation.
* **E4 - top-k.** Accuracy was flat at k = 2, 4, 8 because the whole corpus is only 11 chunks; tokens grew with k.
  The baseline (k = 4) scored 0.786 here but 0.857 in E1/E3/E5 with identical settings, confirming that +/- one question
  is noise on a 14-question set.
* **E5 - grounding.** Without retrieval the model produced **7 unsupported statements** (numbers that appear nowhere in the
  bank's documents) and answered the unanswerable questions instead of refusing. With RAG: **zero**. This is the core
  evidence for grounding in a bank setting.
* **Guardrails.** All 4 attack/scope prompts were handled correctly with zero model calls (0 tokens).
* **Retrieval misses.** Hit rate 0.833 = 10 of 12 answerable questions cited the expected document; see
  `experiment_runs.csv` for the two misses.

## Recommended configuration (committed in `.env.example` and `docker-compose.yml`)

| Setting | Value | Justification from the results |
|---|---|---|
| Policy prompt | **`policy_qa/v2`** | Ties v3 on accuracy (0.857) and format (0.923) at 34% fewer tokens and lower latency (E1). v3 kept as an alternative if the corpus or refusal cases grow |
| Reasoning effort | **`none`** | Same accuracy at every level; highest consistency (0.533) and fewest tokens (E2) |
| Output budget | 2,000 / 2,500 `max_completion_tokens` | No empty `length` replies in any run |
| Temperature / top_p | not sent | gpt-5.1 fixes them; 0.1 / 0.3 kept configured for a non-reasoning fallback model |
| Chunk size / overlap | **600 / 100 tokens** | Best accuracy (E3); 300 splits conditions from rules |
| Top-k | **4** | k = 2 ties on accuracy and saves ~10% tokens on this 11-chunk corpus, but k = 4 leaves headroom for questions that span several documents as the corpus grows (E4) |
| Similarity threshold | **0.78** (ada-002) | Both unanswerable questions returned the safe not-found answer; 10 of 12 answerable questions retrieved the right document |
| Grounding | RAG only | 0 vs 7 unsupported statements (E5) |
