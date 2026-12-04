"""Azure OpenAI wrapper: chat + embeddings with retry/back-off, timeout and
content-filter handling, and token-usage accounting for every call."""
import os
import random
import time

from common import log_event

CHAT_DEPLOYMENT = os.getenv("AZURE_OPENAI_CHAT_DEPLOYMENT", "")
EMBED_DEPLOYMENT = os.getenv("AZURE_OPENAI_EMBEDDING_DEPLOYMENT", "")
API_VERSION = os.getenv("AZURE_OPENAI_API_VERSION", "2025-04-01-preview")
REASONING_EFFORT = os.getenv("AI_REASONING_EFFORT", "none")


def _is_reasoning(name: str) -> bool:
    """Reasoning models (gpt-5*, o1/o3/o4) reject temperature/top_p/max_tokens and use
    max_completion_tokens + reasoning_effort instead. AI_REASONING_MODEL overrides detection."""
    flag = os.getenv("AI_REASONING_MODEL", "auto").lower()
    if flag in ("true", "1", "yes"):
        return True
    if flag in ("false", "0", "no"):
        return False
    return name.lower().startswith(("gpt-5", "o1", "o3", "o4"))


REASONING_MODEL = _is_reasoning(CHAT_DEPLOYMENT)


def _endpoint() -> str:
    """Accept the resource URL with or without a trailing /openai or /openai/v1 path."""
    ep = os.environ["AZURE_OPENAI_ENDPOINT"].strip().rstrip("/")
    for suffix in ("/openai/v1", "/openai"):
        if ep.endswith(suffix):
            ep = ep[: -len(suffix)]
    return ep + "/"
TIMEOUT = float(os.getenv("AI_REQUEST_TIMEOUT_SECONDS", "30"))
MAX_RETRIES = int(os.getenv("AI_MAX_RETRIES", "3"))


class AIUnavailable(Exception):
    """Azure OpenAI not configured or still failing after retries."""


class ContentFiltered(Exception):
    """Azure OpenAI content filter blocked the prompt or the completion."""


def configured() -> bool:
    return bool(os.getenv("AZURE_OPENAI_ENDPOINT") and os.getenv("AZURE_OPENAI_KEY") and CHAT_DEPLOYMENT and EMBED_DEPLOYMENT)


_client = None


def client():
    global _client
    if not configured():
        raise AIUnavailable("Azure OpenAI is not configured (endpoint, key, chat and embedding deployments are required)")
    if _client is None:
        from openai import AzureOpenAI
        _client = AzureOpenAI(azure_endpoint=_endpoint(), api_key=os.environ["AZURE_OPENAI_KEY"],
                              api_version=API_VERSION, timeout=TIMEOUT, max_retries=0)  # we retry ourselves
    return _client


class Usage:
    """Accumulates token usage across all model calls made for one request."""

    def __init__(self):
        self.prompt_tokens = self.completion_tokens = self.embedding_tokens = self.reasoning_tokens = self.calls = 0

    @property
    def total_tokens(self):
        return self.prompt_tokens + self.completion_tokens

    def as_dict(self):
        return {"prompt_tokens": self.prompt_tokens, "completion_tokens": self.completion_tokens,
                "total_tokens": self.total_tokens, "reasoning_tokens": self.reasoning_tokens,
                "embedding_tokens": self.embedding_tokens, "model_calls": self.calls}


def _is_content_filter(exc) -> bool:
    body = getattr(exc, "body", None) or {}
    code = (body.get("code") if isinstance(body, dict) else None) or getattr(exc, "code", None)
    inner = body.get("innererror", {}) if isinstance(body, dict) else {}
    return code == "content_filter" or inner.get("code") == "ResponsibleAIPolicyViolation" or "content_filter" in str(exc)


def _with_retry(fn, kind: str):
    import openai
    delay = 1.0
    for attempt in range(1, MAX_RETRIES + 2):
        try:
            return fn()
        except openai.BadRequestError as exc:
            if _is_content_filter(exc):
                log_event("azure content filter triggered", kind=kind, stage="prompt")
                raise ContentFiltered(str(exc))
            raise
        except (openai.RateLimitError, openai.APITimeoutError, openai.APIConnectionError, openai.InternalServerError) as exc:
            status = getattr(exc, "status_code", None) or exc.__class__.__name__
            if attempt > MAX_RETRIES:
                log_event("azure call failed after retries", kind=kind, error=str(status), attempts=attempt)
                raise AIUnavailable(f"Azure OpenAI unavailable ({status}) after {attempt} attempts")
            wait = delay
            http_resp = getattr(exc, "response", None)
            retry_after = http_resp.headers.get("retry-after") if http_resp is not None else None
            if retry_after:
                try:
                    wait = max(wait, float(retry_after))
                except ValueError:
                    pass
            wait = min(wait, 20) + random.uniform(0, 0.5)
            log_event("azure call retry", kind=kind, error=str(status), attempt=attempt, wait_s=round(wait, 2))
            time.sleep(wait)
            delay *= 2


def chat(messages, usage: Usage, *, temperature: float, top_p: float, max_tokens: int,
         tools=None, json_mode: bool = False, deployment: str | None = None, reasoning_effort: str | None = None):
    """Returns the assistant message object. Raises ContentFiltered / AIUnavailable.
    For reasoning models temperature/top_p are not sent (the model fixes them) and max_tokens
    is sent as max_completion_tokens, which also covers the hidden reasoning tokens."""
    dep = deployment or CHAT_DEPLOYMENT
    reasoning = REASONING_MODEL if deployment is None else _is_reasoning(dep)
    effort = reasoning_effort or REASONING_EFFORT
    if reasoning:
        kwargs = dict(model=dep, messages=messages, max_completion_tokens=max_tokens,
                      extra_body={"reasoning_effort": effort})
    else:
        kwargs = dict(model=dep, messages=messages, temperature=temperature, top_p=top_p, max_tokens=max_tokens)
    if tools:
        kwargs["tools"] = tools
        kwargs["tool_choice"] = "auto"
    if json_mode:
        kwargs["response_format"] = {"type": "json_object"}
    start = time.time()
    resp = _with_retry(lambda: client().chat.completions.create(**kwargs), "chat")
    u = resp.usage
    details = getattr(u, "completion_tokens_details", None)
    reasoning_tokens = (getattr(details, "reasoning_tokens", 0) or 0) if details else 0
    usage.prompt_tokens += u.prompt_tokens
    usage.completion_tokens += u.completion_tokens  # includes reasoning tokens (billed as output)
    usage.reasoning_tokens += reasoning_tokens
    usage.calls += 1
    choice = resp.choices[0]
    sampling = ({"reasoning_effort": effort, "max_completion_tokens": max_tokens} if reasoning
                else {"temperature": temperature, "top_p": top_p, "max_tokens": max_tokens})
    log_event("llm_call", kind="chat", deployment=dep, prompt_tokens=u.prompt_tokens, completion_tokens=u.completion_tokens,
              reasoning_tokens=reasoning_tokens, total_tokens=u.total_tokens, finish_reason=choice.finish_reason,
              latency_ms=int((time.time() - start) * 1000), **sampling)
    if choice.finish_reason == "length" and not (choice.message.content or choice.message.tool_calls):
        log_event("completion empty: token budget used up by reasoning", deployment=dep, max_tokens=max_tokens)
    if choice.finish_reason == "content_filter":
        log_event("azure content filter triggered", kind="chat", stage="completion")
        raise ContentFiltered("completion filtered")
    return choice.message


def embed(texts: list[str], usage: Usage | None = None) -> list[list[float]]:
    start = time.time()
    resp = _with_retry(lambda: client().embeddings.create(model=EMBED_DEPLOYMENT, input=texts), "embedding")
    tokens = getattr(resp.usage, "total_tokens", 0) or getattr(resp.usage, "prompt_tokens", 0)
    if usage:
        usage.embedding_tokens += tokens
    log_event("llm_call", kind="embedding", deployment=EMBED_DEPLOYMENT, inputs=len(texts), total_tokens=tokens,
              latency_ms=int((time.time() - start) * 1000))
    return [d.embedding for d in resp.data]
