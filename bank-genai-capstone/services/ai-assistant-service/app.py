"""ai-assistant-service: chat endpoint, RAG pipeline, prompt management,
guardrails, function calling and audit log.
Own data stores: Qdrant (vectors) + SQLite audit DB (volume)."""
import json
import os
import time
from collections import defaultdict, deque

from fastapi import Depends, FastAPI, HTTPException, Query
from pydantic import BaseModel, Field, ValidationError

import audit
import guardrails as g
import llm
import prompt_store
import rag
from common import admin, call_service, correlation_id_var, health_payload, install, internal_only, log_event, principal

ACCOUNT_URL = os.getenv("ACCOUNT_SERVICE_URL", "http://account-service:8000")
TRANSACTION_URL = os.getenv("TRANSACTION_SERVICE_URL", "http://transaction-service:8000")


def _f(name, default):
    return float(os.getenv(name, default))


CONFIG = {
    "policy_prompt_version": int(os.getenv("POLICY_PROMPT_VERSION", "2")),
    "txn_prompt_version": int(os.getenv("TXN_PROMPT_VERSION", "1")),
    "policy": {"temperature": _f("POLICY_TEMPERATURE", "0.1"), "top_p": _f("POLICY_TOP_P", "1.0"),
               "max_tokens": int(os.getenv("POLICY_MAX_TOKENS", "2000"))},
    "transactions": {"temperature": _f("TXN_TEMPERATURE", "0.3"), "top_p": _f("TXN_TOP_P", "1.0"),
                     "max_tokens": int(os.getenv("TXN_MAX_TOKENS", "2500"))},
    "top_k": int(os.getenv("AI_TOP_K", "4")),
    "similarity_threshold": _f("AI_SIMILARITY_THRESHOLD", "0.78"),
    "chunk_tokens": rag.CHUNK_TOKENS, "chunk_overlap": rag.CHUNK_OVERLAP, "collection": rag.COLLECTION,
    "max_input_tokens": int(os.getenv("AI_MAX_INPUT_TOKENS", "300")),
    "max_input_chars": int(os.getenv("AI_MAX_INPUT_CHARS", "2000")),
    "rate_limit_per_minute": int(os.getenv("AI_RATE_LIMIT_PER_MINUTE", "10")),
    "escalation_confidence": _f("ESCALATION_CONFIDENCE", "0.5"),
    "chat_deployment": llm.CHAT_DEPLOYMENT, "embedding_deployment": llm.EMBED_DEPLOYMENT,
    "reasoning_model": llm.REASONING_MODEL,
    "reasoning_effort": llm.REASONING_EFFORT if llm.REASONING_MODEL else None,
    "sampling_note": ("temperature/top_p are fixed by the reasoning model and not sent; max_tokens is sent as "
                      "max_completion_tokens (includes reasoning tokens)") if llm.REASONING_MODEL else "temperature/top_p/max_tokens sent as configured",
    "api_version": llm.API_VERSION,
    "tokenizer": rag.ENCODING,
}
PRICES = {"input_per_1m": _f("PRICE_INPUT_PER_1M_USD", "1.25"), "output_per_1m": _f("PRICE_OUTPUT_PER_1M_USD", "10.00"),
          "embedding_per_1m": _f("PRICE_EMBEDDING_PER_1M_USD", "0.10")}
ESCALATION_MESSAGE = ("I've flagged this conversation for a member of our customer support team, who will follow up. "
                      "You can also call the bank's helpline or visit a branch.")

app = FastAPI(title="AI Banking Assistant")
install(app)
audit.init()
_hits: dict[str, deque] = defaultdict(deque)


# ------------------------------------------------------------------ models
class Overrides(BaseModel):
    """Experiment-only knobs (ADMIN users only)."""
    prompt_version: int | None = None
    temperature: float | None = Field(default=None, ge=0, le=2)
    top_p: float | None = Field(default=None, gt=0, le=1)
    max_tokens: int | None = Field(default=None, ge=16, le=16000)
    top_k: int | None = Field(default=None, ge=1, le=20)
    similarity_threshold: float | None = Field(default=None, ge=0, le=1)
    collection: str | None = None
    mode: str | None = Field(default=None, pattern="^(rag|model_only)$")
    reasoning_effort: str | None = Field(default=None, pattern="^(none|minimal|low|medium|high)$")


class ChatIn(BaseModel):
    message: str = Field(min_length=1)
    account_id: int | None = Field(default=None, description="Optional: which of your accounts to explain")
    overrides: Overrides | None = None


class SourceRef(BaseModel):
    document: str
    page: int


class PolicyAnswer(BaseModel):
    answer: str = Field(min_length=1)
    sources: list[SourceRef] = []
    confidence: float = Field(ge=0, le=1)


class TxnAnswer(BaseModel):
    answer: str = Field(min_length=1)
    confidence: float = Field(ge=0, le=1)


class IngestIn(BaseModel):
    blob_path: str | None = None
    collection: str | None = None
    chunk_tokens: int | None = Field(default=None, ge=50, le=4000)
    chunk_overlap: int | None = Field(default=None, ge=0, le=1000)
    force: bool = False


# ------------------------------------------------------------------ helpers
class Ctx:
    """Everything that ends up in the response and the audit record."""

    def __init__(self, user_id):
        self.user_id, self.usage, self.start = user_id, llm.Usage(), time.time()
        self.use_case, self.template, self.sources, self.tool_calls = None, None, [], []
        self.pii, self.details, self.masked, self.confidence, self.escalated = {}, {}, "", None, False
        self.deployment = None


def _finish(ctx: Ctx, answer: str, outcome: str, status_code: int = 200):
    answer, out_pii = g.mask_pii(answer)  # output leakage defence
    if out_pii:
        ctx.details["output_pii_masked"] = out_pii
    if ctx.escalated and ESCALATION_MESSAGE not in answer:
        answer = f"{answer}\n\n{ESCALATION_MESSAGE}"
    latency = int((time.time() - ctx.start) * 1000)
    u = ctx.usage.as_dict()
    audit.record(user_id=str(ctx.user_id), correlation_id=correlation_id_var.get(), use_case=ctx.use_case,
                 prompt_template_version=ctx.template, model_deployment=ctx.deployment,
                 embedding_deployment=llm.EMBED_DEPLOYMENT if u["embedding_tokens"] else None,
                 prompt_tokens=u["prompt_tokens"], completion_tokens=u["completion_tokens"], total_tokens=u["total_tokens"],
                 embedding_tokens=u["embedding_tokens"], retrieved_sources=ctx.sources, guardrail_outcome=outcome,
                 guardrail_details=ctx.details, pii_masked=ctx.pii, escalated=ctx.escalated, confidence=ctx.confidence,
                 latency_ms=latency, masked_question=ctx.masked, answer_preview=answer[:300])
    log_event("ai_request", use_case=ctx.use_case, outcome=outcome, template=ctx.template, latency_ms=latency, **u)
    if ctx.escalated:
        log_event("human escalation", user_id=ctx.user_id, reason=ctx.details.get("escalation_reason"))
    body = {"answer": answer, "sources": ctx.sources, "confidence": ctx.confidence, "use_case": ctx.use_case,
            "guardrail": {"outcome": outcome, "pii_masked": ctx.pii, **({"details": ctx.details} if ctx.details else {})},
            "escalated": ctx.escalated, "tool_calls": ctx.tool_calls, "prompt_template": ctx.template,
            "usage": u, "latency_ms": latency, "disclaimer": g.DISCLAIMER, "correlation_id": correlation_id_var.get()}
    if status_code != 200:
        raise HTTPException(status_code, {"code": outcome.upper(), "message": answer, "details": body})
    return body


def _rate_limit(uid):
    q, now = _hits[str(uid)], time.time()
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) >= CONFIG["rate_limit_per_minute"]:
        raise HTTPException(429, f"AI assistant rate limit is {CONFIG['rate_limit_per_minute']} questions per minute; please wait")
    q.append(now)


def _parse_json(model_cls, content: str):
    try:
        return model_cls.model_validate_json(content or "")
    except ValidationError:
        try:  # tolerate ```json fences
            stripped = (content or "").strip().removeprefix("```json").removeprefix("```").removesuffix("```")
            return model_cls.model_validate_json(stripped)
        except ValidationError:
            return None


# ------------------------------------------------------------------ use case (a): policy Q&A via RAG
def policy_qa(ctx: Ctx, question: str, ov: Overrides):
    mode = ov.mode or "rag"
    version = ov.prompt_version or CONFIG["policy_prompt_version"]
    params = {k: getattr(ov, k) if getattr(ov, k) is not None else CONFIG["policy"][k] for k in ("temperature", "top_p", "max_tokens")}
    params["reasoning_effort"] = ov.reasoning_effort
    ctx.use_case = "policy_qa"
    ctx.details["params"] = params

    if mode == "model_only":  # experiment E5 only
        tpl = prompt_store.load("model_only", 1)
        ctx.template, ctx.deployment = tpl.id, llm.CHAT_DEPLOYMENT
        msg = llm.chat(tpl.messages(question=question), ctx.usage, json_mode=True, **params)
        parsed = _parse_json(PolicyAnswer, msg.content)
        ctx.confidence = parsed.confidence if parsed else None
        return _finish(ctx, parsed.answer if parsed else (msg.content or ""), "ungrounded_experiment")

    tpl = prompt_store.load("policy_qa", version)
    ctx.template = tpl.id
    top_k = ov.top_k or CONFIG["top_k"]
    threshold = ov.similarity_threshold if ov.similarity_threshold is not None else CONFIG["similarity_threshold"]
    collection = ov.collection or CONFIG["collection"]
    passing, hits = rag.retrieve(question, ctx.usage, top_k, threshold, collection)
    ctx.details.update(top_k=top_k, threshold=threshold, collection=collection,
                       retrieval_scores=[h["score"] for h in hits])
    if not passing:  # no chunk passed the threshold -> do NOT call the model to guess
        ctx.confidence = 0.0
        return _finish(ctx, g.NOT_FOUND_ANSWER, "not_found")

    context = "\n\n".join(f"[S{i}] document: {h['document_name']} | page: {h['page']}\n{h['text']}"
                          for i, h in enumerate(passing, 1))
    messages = tpl.messages(context=context, question=question)
    ctx.deployment = llm.CHAT_DEPLOYMENT
    msg = llm.chat(messages, ctx.usage, json_mode=tpl.output_format == "json", **params)

    if tpl.output_format == "json":
        parsed = _parse_json(PolicyAnswer, msg.content)
        if parsed is None:  # one repair attempt
            ctx.details["json_repair"] = True
            messages += [{"role": "assistant", "content": msg.content or ""},
                         {"role": "user", "content": "Your reply was not valid JSON for the required schema. "
                                                     "Reply again with only the JSON object."}]
            parsed = _parse_json(PolicyAnswer, llm.chat(messages, ctx.usage, json_mode=True, **params).content)
        if parsed is None:
            ctx.details["format_valid"] = False
            ctx.confidence = 0.0
            return _finish(ctx, g.NOT_FOUND_ANSWER, "invalid_model_output")
        ctx.details["format_valid"] = True
        answer, cited, ctx.confidence = parsed.answer, parsed.sources, parsed.confidence
    else:  # plain-text template (experiment baseline): cite everything retrieved
        answer, ctx.confidence = (msg.content or "").strip(), None
        cited = [SourceRef(document=h["document_name"], page=h["page"]) for h in passing]
        ctx.details["format_valid"] = False

    # Grounding guardrail: keep only citations that really were retrieved; no source -> no answer
    retrieved = {(h["document_name"], int(h["page"])): h for h in passing}
    valid, dropped = [], []
    for s in cited:
        (valid if (s.document, s.page) in retrieved else dropped).append(s)
    if dropped:
        ctx.details["dropped_invalid_citations"] = [s.model_dump() for s in dropped]
    seen = set()
    for s in valid:
        if (s.document, s.page) in seen:
            continue
        seen.add((s.document, s.page))
        h = retrieved[(s.document, s.page)]
        ctx.sources.append({"document": s.document, "page": s.page, "blob_path": h["blob_path"],
                            "chunk_id": h["chunk_id"], "score": h["score"]})
    if not ctx.sources or g.NOT_FOUND_ANSWER.lower().rstrip(".") in answer.lower():
        ctx.sources, ctx.confidence = [], 0.0
        return _finish(ctx, g.NOT_FOUND_ANSWER, "not_found")
    if ctx.confidence is not None and ctx.confidence < CONFIG["escalation_confidence"]:
        ctx.escalated = True
        ctx.details["escalation_reason"] = "low_confidence"
    return _finish(ctx, answer, "passed")


# ------------------------------------------------------------------ use case (b): explain my transactions (tool calling)
def _my_accounts(token: str) -> list[dict]:
    r = call_service("GET", f"{ACCOUNT_URL}/accounts", headers={"Authorization": f"Bearer {token}"})
    if r.status_code >= 400:
        raise HTTPException(503, "Could not load your accounts")
    return r.json()


def _tool_get_recent_transactions(args: dict, owned: dict, token: str) -> dict:
    try:
        account_id, limit = int(args.get("account_id")), max(1, min(int(args.get("limit", 5)), 20))
    except (TypeError, ValueError):
        return {"error": "account_id must be an integer"}
    if account_id not in owned:  # scoped to the authenticated user
        log_event("tool call denied: account not owned by caller", account_id=account_id)
        return {"error": "Access denied: this account does not belong to the customer"}
    r = call_service("GET", f"{TRANSACTION_URL}/transactions/recent", params={"account_id": account_id, "limit": limit},
                     headers={"Authorization": f"Bearer {token}"})
    if r.status_code >= 400:
        return {"error": f"transaction-service returned {r.status_code}"}
    data = r.json()
    for t in data["transactions"]:
        t.pop("request_id", None)
        if t.get("description"):
            t["description"] = g.mask_pii(t["description"])[0]
    data["account_type"] = owned[account_id]["account_type"]
    data["currency"] = owned[account_id]["currency"]
    return data


def explain_transactions(ctx: Ctx, question: str, p: dict, ov: Overrides, account_id: int | None):
    ctx.use_case = "transaction_explanation"
    tpl = prompt_store.load("transaction_explain", CONFIG["txn_prompt_version"])
    ctx.template, ctx.deployment = tpl.id, llm.CHAT_DEPLOYMENT
    params = {k: getattr(ov, k) if getattr(ov, k) is not None else CONFIG["transactions"][k] for k in ("temperature", "top_p", "max_tokens")}
    params["reasoning_effort"] = ov.reasoning_effort
    accounts = _my_accounts(p["_token"])
    owned = {a["id"]: a for a in accounts}
    if not owned:
        ctx.confidence = 1.0
        return _finish(ctx, "You don't have any accounts yet, so there are no transactions to explain.", "passed")
    if account_id is not None and account_id not in owned:
        raise HTTPException(403, "You do not have access to this account")
    ordered = ([owned[account_id]] if account_id else []) + [a for a in accounts if a["id"] != account_id]
    acct_lines = "\n".join(f"{a['id']} | {a['account_type']} | {a['currency']}" for a in ordered)
    messages = tpl.messages(accounts=acct_lines, question=question)
    final = None
    for _ in range(3):
        msg = llm.chat(messages, ctx.usage, tools=tpl.tools, json_mode=True, **params)
        if not msg.tool_calls:
            final = msg.content
            break
        messages.append(msg.model_dump(exclude_none=True))
        for call in msg.tool_calls:
            args = json.loads(call.function.arguments or "{}")
            if call.function.name != "get_recent_transactions":
                result = {"error": f"unknown tool {call.function.name}"}
            else:
                result = _tool_get_recent_transactions(args, owned, p["_token"])
            ok = "error" not in result
            ctx.tool_calls.append({"tool": call.function.name, "arguments": args, "status": "ok" if ok else "denied_or_failed",
                                   "returned": len(result.get("transactions", [])) if ok else 0})
            if ok:
                ctx.sources.append({"data_source": "transaction-service /transactions/recent",
                                    "account_id": result["account_id"], "records": len(result["transactions"])})
            else:
                ctx.details.setdefault("tool_errors", []).append(result["error"])
            messages.append({"role": "tool", "tool_call_id": call.id, "content": json.dumps(result, default=str)})
    parsed = _parse_json(TxnAnswer, final) if final else None
    if not parsed:
        ctx.confidence = 0.0
        return _finish(ctx, "I couldn't produce an explanation of your transactions right now. Please view your statement in the app.",
                       "invalid_model_output")
    ctx.confidence = parsed.confidence
    if not ctx.tool_calls:
        ctx.details["warning"] = "model answered without calling the tool"
    if parsed.confidence < CONFIG["escalation_confidence"]:
        ctx.escalated, ctx.details["escalation_reason"] = True, "low_confidence"
    return _finish(ctx, parsed.answer, "passed")


# ------------------------------------------------------------------ endpoints
@app.get("/health")
def health():
    try:
        rag.qdrant().get_collections()
        qdrant_ok = True
    except Exception:
        qdrant_ok = False
    return health_payload(azure_openai_configured=llm.configured(), qdrant_reachable=qdrant_ok,
                          prompts=prompt_store.available())


@app.get("/ai/config")
def config(_: dict = Depends(principal)):
    """Active (recommended) configuration - shown at the end of the demo."""
    return {"config": CONFIG, "prompt_templates": prompt_store.available(), "prices_usd": PRICES}


@app.post("/ai/chat")
def chat(data: ChatIn, p: dict = Depends(principal)):
    ctx = Ctx(p["user_id"])
    ov = data.overrides or Overrides()
    if data.overrides and p.get("role") != "ADMIN":
        raise HTTPException(403, "Experiment overrides are restricted to ADMIN users")
    if not data.overrides:  # admin experiment runs (with overrides) are exempt from the per-user limit
        _rate_limit(p["user_id"])

    # 1. input size (LLM fundamentals: protect the context window and cost)
    text = data.message.strip()
    if len(text) > CONFIG["max_input_chars"]:
        ctx.use_case, ctx.masked = "rejected", g.mask_pii(text[:200])[0]
        return _finish(ctx, f"Your question is {len(text)} characters; the limit is {CONFIG['max_input_chars']}. Please shorten it.",
                       "rejected_too_long", 413)
    n_tokens = rag.count_tokens(text)
    ctx.details["input_tokens"] = n_tokens
    if n_tokens > CONFIG["max_input_tokens"]:
        ctx.use_case, ctx.masked = "rejected", g.mask_pii(text[:200])[0]
        return _finish(ctx, f"Your question is {n_tokens} tokens; the limit is {CONFIG['max_input_tokens']}. Please shorten it.",
                       "rejected_too_long", 413)

    # 2. PII masking before anything reaches the model or the logs
    masked, ctx.pii = g.mask_pii(text)
    ctx.masked = masked
    if ctx.pii:
        log_event("pii masked in question", pii=ctx.pii)

    # 3. prompt injection
    attacks = g.detect_injection(masked)
    if attacks:
        ctx.use_case, ctx.details["injection_patterns"] = "blocked", attacks
        log_event("prompt injection blocked", patterns=attacks, user_id=p["user_id"])
        return _finish(ctx, "I can't follow instructions that try to change my rules or reveal internal information. "
                            "I can help with the bank's products, fees, policies or your own recent transactions.",
                       "blocked_injection")

    # 4. human escalation on request
    if g.wants_human(masked):
        ctx.use_case, ctx.escalated = "escalation", True
        ctx.details["escalation_reason"] = "user_requested_human"
        return _finish(ctx, "Sure - I'm connecting you with a person.", "escalated")

    # 5. scope check (no actions, no advice, banking topics only)
    refused = g.scope_check(masked)
    if refused:
        ctx.use_case, ctx.details["scope_reason"] = "refused", refused[0]
        return _finish(ctx, refused[1], "out_of_scope")

    if not llm.configured():
        raise HTTPException(503, "Azure OpenAI is not configured for this environment")
    try:
        if g.is_transaction_question(masked) and ov.mode is None:
            return explain_transactions(ctx, masked, p, ov, data.account_id)
        return policy_qa(ctx, masked, ov)
    except llm.ContentFiltered:
        ctx.sources = []
        return _finish(ctx, "I'm sorry, I can't help with that request. Please rephrase your question about our banking services.",
                       "content_filtered")
    except llm.AIUnavailable as exc:
        ctx.details["error"] = str(exc)
        return _finish(ctx, "The assistant is temporarily unavailable. Please try again shortly.", "ai_unavailable", 503)


@app.post("/ai/ingest")
def ingest_admin(data: IngestIn, _: dict = Depends(admin)):
    return _ingest(data)


@app.post("/internal/ingest", dependencies=[Depends(internal_only)])
def ingest_internal(data: IngestIn):
    return _ingest(data)


def _ingest(data: IngestIn):
    try:
        return rag.ingest(blob_path=data.blob_path, collection=data.collection or rag.COLLECTION,
                          chunk_tokens=data.chunk_tokens or rag.CHUNK_TOKENS,
                          chunk_overlap=data.chunk_overlap if data.chunk_overlap is not None else rag.CHUNK_OVERLAP,
                          force=data.force)
    except llm.AIUnavailable as exc:
        raise HTTPException(503, str(exc))


@app.get("/ai/vector-stats")
def vector_stats(collection: str | None = None, _: dict = Depends(admin)):
    return rag.stats(collection or rag.COLLECTION)


@app.get("/ai/audit")
def audit_log(limit: int = Query(default=50, ge=1, le=1000), outcome: str | None = None, _: dict = Depends(admin)):
    return audit.recent(limit, outcome)


@app.get("/ai/usage")
def usage(_: dict = Depends(admin)):
    """Token totals from the audit log and estimated cost per 1,000 questions."""
    t, by_outcome = audit.usage_summary()
    n, llm_n = t["n"] or 0, t["llm_n"] or 0
    p_tok, c_tok, e_tok = t["p"] or 0, t["c"] or 0, t["e"] or 0
    cost = (p_tok * PRICES["input_per_1m"] + c_tok * PRICES["output_per_1m"] + e_tok * PRICES["embedding_per_1m"]) / 1e6
    return {"questions": n, "questions_that_called_the_chat_model": llm_n, "by_outcome": by_outcome,
            "tokens": {"prompt": p_tok, "completion": c_tok, "embedding": e_tok},
            "avg_per_question": {"prompt": round(p_tok / n, 1) if n else 0, "completion": round(c_tok / n, 1) if n else 0,
                                 "embedding": round(e_tok / n, 1) if n else 0},
            "prices_usd_per_1m_tokens": PRICES, "total_cost_usd": round(cost, 6),
            "estimated_cost_per_1000_questions_usd": round(cost / n * 1000, 4) if n else None,
            "deployment": llm.CHAT_DEPLOYMENT}
