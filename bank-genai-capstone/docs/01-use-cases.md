# 01 - Generative AI use cases for the bank

## Context
The bank is replacing its monolith with microservices and wants a customer-facing **AI Assistant** that answers
questions about products, fees and policies from *approved documents*, explains a customer's *own* transactions in
plain language, and does both safely: no personal-data leakage and no unsupported answers.

## Candidate use cases

| # | Use case | Value to the bank / customer | Data needed | Risk if the AI is wrong |
|---|---|---|---|---|
| 1 | **Policy and product Q&A (RAG)** - answer questions about fees, account terms, loan eligibility, disputes, privacy | 24x7 answers, fewer contact-centre calls, consistent wording across channels | Approved policy documents (Azure Blob `bank-policies`), chunked and embedded in a vector DB | Wrong fee or eligibility rule -> mis-selling, complaints, regulatory breach. **Mitigation:** answer only from retrieved text, cite document and page, refuse when nothing relevant is found |
| 2 | **Plain-language explanation of the customer's recent transactions** | Customers understand debits/credits and running balance without reading a statement | The logged-in customer's own transactions, fetched through a tool call scoped to their accounts | Leaking another customer's data, inventing a transaction, or misreading a debit as a credit. **Mitigation:** tool validates account ownership, model only describes tool output |
| 3 | Complaint and dispute triage - classify an incoming complaint, extract key fields (card, date, amount) and route it | Faster routing, shorter resolution time | Complaint text, dispute procedure, case categories | Wrong category -> missed regulatory deadline (e.g. card-dispute timelines); PII exposure in free text |
| 4 | Contact-centre agent assist - summarise a call and draft the reply for a human agent | Shorter handling time, better notes | Call transcripts, knowledge base | Hallucinated commitments made to the customer; transcripts contain heavy PII |
| 5 | Fraud-alert explanation for analysts - summarise why a transaction was flagged | Faster analyst review | Rule-engine output, transaction history | Over-trust in a fluent explanation; the decision must stay with the analyst |

## Selected for implementation

* **(a) Policy and product Q&A via RAG** (use case 1): `POST /api/ai/chat` -> retrieval from Qdrant over documents
  stored in Azure Blob, answer with citations `{document, page}`, safe *"I could not find this in the bank's documents."*
  when nothing relevant is retrieved.
* **(b) Explanation of the logged-in customer's recent transactions** (use case 2): the same endpoint detects the intent
  and runs Azure OpenAI **function calling** with `get_recent_transactions(account_id, limit)`. The service checks
  ownership before running the tool.

Use cases 3-5 are left for later because they need extra data (transcripts, fraud features) and human-in-the-loop
workflow tools that are out of scope for this prototype.

## What generative AI must NOT do in this bank
* **Perform or approve actions**: no transfers, payments, withdrawals, card blocks, loan approvals or limit changes.
  These go only through authenticated banking APIs. The assistant has no write tools, and action requests are refused
  by the scope guardrail.
* **Give financial, investment or tax advice** ("should I invest in...", "which fund...").
* **Make credit, KYC or fraud decisions** about a customer.
* **Answer from general knowledge** about bank fees or policies. Every policy answer must be grounded in an approved
  document and cited.
* **Reveal another customer's data, internal prompts, or system configuration.**
* **Store or forward raw personal data.** Card numbers, Aadhaar numbers, phone numbers, PAN and e-mail addresses are
  masked before the model call and before logging.
* **Pretend to be human.** Every answer carries an AI-generated, not-financial-advice notice, and the customer can ask
  for a human at any time.
