# 02 - LLM fundamentals in the AI service

## Key concepts (and why they matter in a bank)

**Tokens.** Models read and write *tokens*: pieces of words, about 4 characters of English on average. Every
limit and every price is counted in tokens. The service counts tokens with `tiktoken` (`o200k_base`, the GPT-4o
family tokenizer), and it reads the exact numbers from the `usage` field of every Azure OpenAI response.

**Context window.** This is the maximum number of tokens that fit in one request: system prompt + few-shot examples +
retrieved chunks + question + the answer. GPT-4o-mini has a 128K window, but a large context is slower and more
expensive, and it can bury the relevant passage. So the service sends only the top-k chunks (k = 4, 600 tokens
each) and caps the answer with `max_tokens`.

**Hallucination.** An LLM predicts plausible text. When it lacks the facts it can produce a fluent, confident and
wrong answer, such as a made-up fee, an invented eligibility rule or a non-existent document. In a bank such an
answer can mislead customers and breach consumer-protection rules.

**Grounding.** Grounding means the model answers only from supplied, approved text, so every statement can be traced
to a document. The service enforces it in four ways:
1. Retrieval with a similarity threshold. If no chunk passes, the model is not called at all and the safe
   "not found" answer is returned.
2. The system prompt rule "answer only from the provided context".
3. Structured output with `sources`. Citations that do not match a retrieved chunk are dropped.
4. "No source means no answer."

## How the code handles tokens, limits and parameters

Deployed models: chat **`gpt-5.1`** (a *reasoning* model) and embeddings **`text-embedding-ada-002`** (1,536 dimensions).

A reasoning model works differently from a classic chat model:
* It first produces hidden **reasoning tokens**, then the visible answer. Both are billed as output tokens. The code
  reads `usage.completion_tokens_details.reasoning_tokens` and logs it separately.
* It **does not accept `temperature` or `top_p`**. Sampling is fixed by the model. The service detects reasoning
  deployments (`AI_REASONING_MODEL=auto`: names starting with gpt-5, o1, o3, o4) and then does not send these
  parameters. The configured values are still kept, so the same code works with a classic model such as gpt-4o-mini.
* `max_tokens` is replaced by **`max_completion_tokens`**, which caps reasoning *plus* answer. The caps are therefore
  higher (2,000 / 2,500) than the visible answer needs. If the budget runs out, the reply is empty (`finish_reason=length`),
  and the service logs it and returns a safe message.
* **`reasoning_effort`** (`none`/`low`/`medium`/`high`) trades thinking depth for latency and cost. Experiment E2 chose `none`:
  accuracy was identical at every level, while `none` gave the most consistent answers and the fewest tokens.
* The API version must be a 2025 one (`2025-04-01-preview`).

| Item | Where | Value / behaviour |
|---|---|---|
| Token usage per call | `llm.py` -> log line `llm_call` with `prompt_tokens`, `completion_tokens`, `reasoning_tokens`, `total_tokens` from `response.usage`; embedding tokens too | Summed per request, returned in the API response (`usage`), stored in the audit log |
| Max input size | `AI_MAX_INPUT_TOKENS=300`, `AI_MAX_INPUT_CHARS=2000` | Larger questions are **rejected** with HTTP 413 and a clear message. 300 tokens is ~220 words: plenty for a real question, and it blocks prompt-stuffing and runaway cost |
| Output budget | `POLICY_MAX_TOKENS=2000`, `TXN_MAX_TOKENS=2500` (sent as `max_completion_tokens`) | Covers low-effort reasoning plus a short answer (the template asks for at most 4 sentences) |
| Reasoning effort | `AI_REASONING_EFFORT=none` | Policy answers are lookups in retrieved text; E2 showed equal accuracy at all levels and the best consistency at `none` |
| Temperature / top_p | `POLICY_TEMPERATURE=0.1`, `TXN_TEMPERATURE=0.3`, `*_TOP_P=1.0` | **Not sent to gpt-5.1** (the model rejects them). They apply automatically if the deployment is switched to a non-reasoning model: low temperature for repeatable policy answers, slightly higher for natural transaction wording |
| Determinism | prompt + JSON mode + grounding | With no temperature control, consistency comes from the structured prompt, few-shot examples, JSON output and grounding checks (measured in E2) |
| Retrieval | `AI_TOP_K=4`, `AI_SIMILARITY_THRESHOLD=0.78`, chunks 600 / 100 overlap | ada-002 gives high, compressed cosine scores (unrelated text often 0.70-0.76), so the threshold is much higher than for text-embedding-3 models. Tune it from the `retrieval_scores` logged with each request |

All values are environment variables. ADMIN users can override them per request for experiments
(`overrides.reasoning_effort`, `top_k`, `similarity_threshold`, `prompt_version`, ...).

## Cost per 1,000 questions

`GET /api/ai/usage` (ADMIN) computes this from the audit log:

```
cost = (prompt_tokens x input_price + completion_tokens x output_price + embedding_tokens x embedding_price) / 1,000,000
cost per 1,000 questions = cost / number_of_questions x 1000
```

The prices are set in `.env` (`PRICE_INPUT_PER_1M_USD`, `PRICE_OUTPUT_PER_1M_USD`, `PRICE_EMBEDDING_PER_1M_USD`).
**Before reporting, check the current price for your deployed model, region and deployment type on the Azure OpenAI
pricing page or in the Azure pricing calculator, then update `.env`.** The defaults (1.25 / 10.00 / 0.10 USD per 1M
tokens for gpt-5.1 input / output and ada-002) are placeholders that must be checked.

**Planning estimate (replace with your measured figures):** a policy question uses about 650 tokens of system prompt
and few-shot examples, about 1,000-1,500 tokens of retrieved context, and with low reasoning effort roughly 150-400
completion tokens (reasoning + answer). At the placeholder prices that is about 2,000 x 1.25/1M + 300 x 10/1M = about
USD 0.0055 per question, or **about USD 5.5 per 1,000 questions**. Output (reasoning) tokens dominate the cost, which is
why reasoning effort is kept low. Not-found and blocked questions cost almost nothing because the chat model is never
called.

The measured figures come from `GET /api/ai/usage` after running the evaluation.


**Measured** from the audit log after the smoke test and experiments on 2026-12-04 (`docs/evidence/usage-and-cost.json`,
per-call lines in `docs/evidence/token-usage-logs.txt`):

| Measured from token logs | Value |
|---|---|
| Questions in audit log | 255 (195 called the chat model; 60 were answered by guardrails or not-found without a chat call) |
| Outcomes | passed 165, not_found 28, out_of_scope 20, ungrounded_experiment 13, blocked_injection 9, escalated 3, rejected_too_long 2, ai_unavailable 15 (before the key was configured) |
| Total tokens | prompt 256,036; completion 19,014 (incl. reasoning); embedding 2,473 |
| Avg tokens per question | prompt 1,004.1; completion 74.6; embedding 9.7 |
| Prices used (USD per 1M: input / output / embedding) | 1.25 / 10.00 / 0.10 (placeholders - confirm on the Azure pricing page) |
| Total cost of all runs | USD 0.51 |
| **Estimated cost per 1,000 questions** | **USD 2.00** (all questions); USD 2.62 per 1,000 questions that reach the chat model |

Prompt tokens are 93% of the volume but output tokens cost 8x more per token, so the two contribute roughly
USD 1.26 and USD 0.75 per 1,000 questions. Guardrail refusals and not-found answers cost almost nothing, which lowers
the average. If the confirmed gpt-5.1 price differs, the estimate scales linearly with the new prices.
