# Prompt templates

Prompts are versioned assets, loaded at runtime by `ai-assistant-service`
(mounted read-only at `/app/prompts`). Nothing is hard-coded in Python.

| Template | Version | Purpose | Output |
|---|---|---|---|
| `policy_qa/v1.yaml` | 1 | Plain prompt (E1 baseline) | text |
| `policy_qa/v2.yaml` | 2 | Structured system prompt (role, tone, scope, refusal, grounding rule) (**active**, chosen in E1) | JSON |
| `policy_qa/v3.yaml` | 3 | v2 + few-shot examples | JSON |
| `transaction_explain/v1.yaml` | 1 | Function calling with `get_recent_transactions` (**active**) | JSON |
| `model_only/v1.yaml` | 1 | No retrieval, used only for experiment E5 | JSON |

Placeholders: `{{context}}`, `{{question}}`, `{{accounts}}`.
The active versions are selected with `POLICY_PROMPT_VERSION` and
`TXN_PROMPT_VERSION`; the version used is written to every audit record.
To change a prompt, add a new file (`v4.yaml`) instead of editing an old one.
