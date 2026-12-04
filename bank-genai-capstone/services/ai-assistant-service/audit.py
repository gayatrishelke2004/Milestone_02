"""Audit store for every AI request (SQLite on a Docker volume).
Only the PII-masked question is stored - never the raw text."""
import json
import os
import sqlite3
import threading
from datetime import datetime, timezone

AUDIT_DB = os.getenv("AI_AUDIT_DB", "/data/audit.db")
_lock = threading.Lock()

COLUMNS = ["id", "timestamp", "user_id", "correlation_id", "use_case", "prompt_template_version", "model_deployment",
           "embedding_deployment", "prompt_tokens", "completion_tokens", "total_tokens", "embedding_tokens",
           "retrieved_sources", "guardrail_outcome", "guardrail_details", "pii_masked", "escalated", "confidence",
           "latency_ms", "masked_question", "answer_preview"]


def _conn():
    d = os.path.dirname(AUDIT_DB)
    if d:
        os.makedirs(d, exist_ok=True)
    c = sqlite3.connect(AUDIT_DB)
    c.row_factory = sqlite3.Row
    return c


def init():
    with _lock, _conn() as c:
        c.execute("""create table if not exists audit(
            id integer primary key autoincrement, timestamp text, user_id text, correlation_id text, use_case text,
            prompt_template_version text, model_deployment text, embedding_deployment text,
            prompt_tokens integer, completion_tokens integer, total_tokens integer, embedding_tokens integer,
            retrieved_sources text, guardrail_outcome text, guardrail_details text, pii_masked text,
            escalated integer, confidence real, latency_ms integer, masked_question text, answer_preview text)""")


def record(**r):
    row = {k: r.get(k) for k in COLUMNS if k != "id"}
    row["timestamp"] = datetime.now(timezone.utc).isoformat()
    for k in ("retrieved_sources", "guardrail_details", "pii_masked"):
        row[k] = json.dumps(row[k] or ([] if k == "retrieved_sources" else {}))
    row["escalated"] = int(bool(row["escalated"]))
    with _lock, _conn() as c:
        c.execute(f"insert into audit({','.join(row)}) values({','.join('?' * len(row))})", list(row.values()))


def recent(limit: int = 100, outcome: str | None = None):
    q, args = "select * from audit", []
    if outcome:
        q, args = q + " where guardrail_outcome = ?", [outcome]
    with _lock, _conn() as c:
        rows = c.execute(q + " order by id desc limit ?", args + [limit]).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        for k in ("retrieved_sources", "guardrail_details", "pii_masked"):
            d[k] = json.loads(d[k]) if d[k] else None
        d["escalated"] = bool(d["escalated"])
        out.append(d)
    return out


def usage_summary():
    with _lock, _conn() as c:
        r = c.execute("""select count(*) n, sum(prompt_tokens) p, sum(completion_tokens) c, sum(embedding_tokens) e,
                         sum(case when model_deployment is not null and total_tokens > 0 then 1 else 0 end) llm_n
                         from audit""").fetchone()
        by = c.execute("select guardrail_outcome, count(*) n from audit group by guardrail_outcome").fetchall()
    return dict(r), {row["guardrail_outcome"]: row["n"] for row in by}
