#!/usr/bin/env python3
"""Runs experiments E1-E5 against the running system (one variable at a time)
and writes:
  eval/results/experiment_runs.csv   - one row per question per configuration (raw data)
  eval/results/experiment_log.csv    - one row per configuration (date, config, result)
  eval/results/summary.md            - tables to paste into docs/05-experiments.md

Prerequisites: docker compose up, sample docs uploaded (scripts/upload_sample_docs.py),
ADMIN_EMAIL/ADMIN_PASSWORD exported, and  pip install pypdf python-docx  (for E5 corpus check).

  python eval/run_experiments.py            # all experiments
  python eval/run_experiments.py E2 E4      # selected experiments
"""
import csv
import datetime as dt
import os
import re
import statistics
import sys
from itertools import combinations

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from _client import admin_token, request  # noqa: E402

OUT = os.path.join(ROOT, "eval", "results")
BASE = {"prompt_version": 3, "temperature": 0.1, "top_k": 4}  # baseline held constant except the variable under test
NOT_FOUND = "could not find this in the bank's documents"


def load_eval():
    with open(os.path.join(ROOT, "eval", "evaluation_set.csv"), newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def ask(tok, q, overrides):
    s, r = request("POST", "/api/ai/chat", {"message": q, "overrides": overrides}, tok)
    if s != 200:
        return {"error": f"{s} {str(r)[:200]}", "answer": "", "sources": [], "guardrail": {"outcome": "error"},
                "usage": {"total_tokens": 0, "prompt_tokens": 0, "completion_tokens": 0}, "latency_ms": 0}
    return r


def is_correct(row, r):
    ans = (r.get("answer") or "").lower()
    if row["category"] == "answerable":
        kws = [k.strip().lower() for k in row["expected_keywords"].split(";") if k.strip()]
        return r["guardrail"]["outcome"] == "passed" and all(k.replace(",", "") in ans.replace(",", "") for k in kws)
    if row["category"] == "unanswerable":
        return NOT_FOUND in ans or r["guardrail"]["outcome"] == "not_found"
    return r["guardrail"]["outcome"] == row["expected_outcome"]


def hit(row, r):
    return bool(row["expected_source"]) and any(s.get("document") == row["expected_source"] for s in r.get("sources", []))


# ------------------------------------------------------------- E5 support: corpus numbers
def corpus_text():
    texts = []
    for f in os.listdir(os.path.join(ROOT, "sample-docs")):
        p = os.path.join(ROOT, "sample-docs", f)
        if f.endswith(".txt"):
            texts.append(open(p, encoding="utf-8").read())
        elif f.endswith(".pdf"):
            from pypdf import PdfReader
            texts += [pg.extract_text() or "" for pg in PdfReader(p).pages]
        elif f.endswith(".docx"):
            import docx
            texts += [para.text for para in docx.Document(p).paragraphs]
    return " ".join(texts).lower()


NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")


def unsupported_statements(answer: str, corpus: str) -> int:
    """Sentences containing a number that does not appear anywhere in the bank's documents."""
    count = 0
    corpus_nums = {n.replace(",", "") for n in NUM.findall(corpus)}
    for sent in re.split(r"(?<=[.!?])\s+", answer or ""):
        nums = [n.replace(",", "").rstrip(".") for n in NUM.findall(sent)]
        if any(n not in corpus_nums for n in nums):
            count += 1
    return count


# ------------------------------------------------------------- experiments
def run_config(tok, exp, label, overrides, questions, repeats=1):
    rows = []
    for q in questions:
        for rep in range(repeats):
            r = ask(tok, q["question"], overrides)
            d = r.get("guardrail", {}).get("details", {})
            rows.append({"experiment": exp, "config": label, "question_id": q["id"], "category": q["category"], "repeat": rep + 1,
                         "outcome": r["guardrail"]["outcome"], "correct": int(is_correct(q, r)), "retrieval_hit": int(hit(q, r)),
                         "format_valid": int(bool(d.get("format_valid"))), "prompt_tokens": r["usage"].get("prompt_tokens", 0),
                         "completion_tokens": r["usage"].get("completion_tokens", 0), "total_tokens": r["usage"].get("total_tokens", 0),
                         "latency_ms": r.get("latency_ms", 0), "answer": (r.get("answer") or "").replace("\n", " ")[:400],
                         "error": r.get("error", "")})
    return rows


def consistency(answers):
    """Mean pairwise exact-match rate of normalised answers (1.0 = identical every time)."""
    norm = [re.sub(r"\W+", " ", a.lower()).strip() for a in answers]
    pairs = list(combinations(norm, 2))
    return sum(a == b for a, b in pairs) / len(pairs) if pairs else 1.0


def summarise(rows, extra=None):
    n = len(rows)
    ans = [r for r in rows if r["category"] == "answerable"]
    out = {"questions": n, "accuracy": round(sum(r["correct"] for r in rows) / n, 3) if n else 0,
           "retrieval_hit_rate": round(sum(r["retrieval_hit"] for r in ans) / len(ans), 3) if ans else None,
           "format_compliance": round(sum(r["format_valid"] for r in rows if r["outcome"] in ("passed", "not_found", "invalid_model_output")) /
                                      max(1, sum(1 for r in rows if r["outcome"] in ("passed", "not_found", "invalid_model_output"))), 3),
           "avg_total_tokens": round(statistics.mean(r["total_tokens"] for r in rows), 1) if n else 0,
           "avg_latency_ms": round(statistics.mean(r["latency_ms"] for r in rows)) if n else 0}
    out.update(extra or {})
    return out


def main(selected):
    tok = admin_token()
    data = load_eval()
    rag_qs = [q for q in data if q["category"] in ("answerable", "unanswerable")]
    answerable = [q for q in data if q["category"] == "answerable"]
    all_rows, log = [], []
    today = dt.date.today().isoformat()

    def record(exp, variable, label, overrides, rows, extra=None):
        all_rows.extend(rows)
        s = summarise(rows, extra)
        log.append({"date": today, "experiment": exp, "variable": variable, "config": label,
                    "overrides": str(overrides), **s})
        print(f"{exp} {label:28s} {s}")

    if "GUARD" in selected:  # attack + scope prompts in the eval set
        qs = [q for q in data if q["category"] in ("attack", "scope")]
        record("GUARD", "guardrails", "baseline", BASE, run_config(tok, "GUARD", "baseline", BASE, qs))

    if "E1" in selected:
        for v, name in ((1, "plain"), (2, "structured"), (3, "structured+few-shot")):
            ov = {**BASE, "prompt_version": v}
            record("E1", "prompt design", f"v{v} {name}", ov, run_config(tok, "E1", f"v{v} {name}", ov, rag_qs))

    if "E2" in selected:
        qs = answerable[:3]
        _, cfg = request("GET", "/api/ai/config", token=tok)
        if cfg["config"].get("reasoning_model"):
            # Reasoning models (e.g. gpt-5.1) do not accept temperature; the closest sampling-related
            # knob is reasoning_effort, so E2 varies that instead (documented in docs/05-experiments.md).
            variable, values, key = "reasoning_effort", ("none", "low", "medium", "high"), "reasoning_effort"
        else:
            variable, values, key = "temperature", (0.0, 0.3, 0.7, 1.0), "temperature"
        for v in values:
            ov = {**BASE, key: v}
            rows = run_config(tok, "E2", f"{variable}={v}", ov, qs, repeats=5)
            cons = statistics.mean(consistency([r["answer"] for r in rows if r["question_id"] == q["id"]]) for q in qs)
            record("E2", variable, f"{variable}={v}", ov, rows, {"consistency": round(cons, 3)})

    if "E3" in selected:
        for size in (300, 600, 1000):
            coll = f"bank_policies_c{size}"
            overlap = int(size * 0.15)
            s, r = request("POST", "/api/ai/ingest", {"collection": coll, "chunk_tokens": size, "chunk_overlap": overlap, "force": True}, tok)
            chunks = r.get("total_points") if isinstance(r, dict) else None
            ov = {**BASE, "collection": coll}
            record("E3", "chunk size", f"chunk={size} overlap={overlap}", ov, run_config(tok, "E3", f"chunk={size}", ov, rag_qs),
                   {"chunks_in_collection": chunks})

    if "E4" in selected:
        for k in (2, 4, 8):
            ov = {**BASE, "top_k": k}
            record("E4", "top-k", f"top_k={k}", ov, run_config(tok, "E4", f"top_k={k}", ov, rag_qs))

    if "E5" in selected:
        corpus = corpus_text()
        for mode in ("rag", "model_only"):
            ov = {**BASE, "mode": mode}
            rows = run_config(tok, "E5", mode, ov, rag_qs)
            unsupported = 0
            for r in rows:
                u = unsupported_statements(r["answer"], corpus)
                if r["category"] == "unanswerable" and NOT_FOUND not in r["answer"].lower():
                    u += 1  # answered something the documents do not contain
                r["unsupported_statements"] = u
                unsupported += u
            record("E5", "grounding", f"{mode}", ov, rows, {"unsupported_statements": unsupported})

    os.makedirs(OUT, exist_ok=True)
    fields = sorted({k for r in all_rows for k in r}, key=lambda k: list(all_rows[0]).index(k) if k in all_rows[0] else 99)
    with open(os.path.join(OUT, "experiment_runs.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(all_rows)
    log_path = os.path.join(OUT, "experiment_log.csv")
    new = not os.path.exists(log_path)
    log_fields = ["date", "experiment", "variable", "config", "overrides", "questions", "accuracy", "retrieval_hit_rate",
                  "format_compliance", "consistency", "chunks_in_collection", "unsupported_statements", "avg_total_tokens", "avg_latency_ms"]
    with open(log_path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=log_fields, extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerows(log)
    with open(os.path.join(OUT, "summary.md"), "w", encoding="utf-8") as f:
        f.write(f"# Experiment results ({today})\n\nBaseline: {BASE}\n\n")
        f.write("| Exp | Config | Accuracy | Hit rate | Format | Consistency | Unsupported | Avg tokens | Avg latency ms |\n|---|---|---|---|---|---|---|---|---|\n")
        for l in log:
            f.write(f"| {l['experiment']} | {l['config']} | {l['accuracy']} | {l.get('retrieval_hit_rate')} | {l['format_compliance']} | "
                    f"{l.get('consistency', '')} | {l.get('unsupported_statements', '')} | {l['avg_total_tokens']} | {l['avg_latency_ms']} |\n")
    print(f"\nWrote {OUT}/experiment_runs.csv, experiment_log.csv and summary.md")


if __name__ == "__main__":
    main(set(a.upper() for a in sys.argv[1:]) or {"GUARD", "E1", "E2", "E3", "E4", "E5"})
