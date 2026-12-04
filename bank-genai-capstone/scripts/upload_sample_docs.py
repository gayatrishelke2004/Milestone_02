#!/usr/bin/env python3
"""Upload every document in sample-docs/ (not the demo-upload folder) through
document-service into the Azure Blob container and ingest it into Qdrant.

  python scripts/upload_sample_docs.py                 # all sample docs
  python scripts/upload_sample_docs.py path/to/file.pdf  # one file (e.g. the demo document)

Needs ADMIN_EMAIL / ADMIN_PASSWORD (same as .env) and GATEWAY_URL (default http://localhost:8080).
"""
import glob
import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
from _client import admin_token, request, upload  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

if __name__ == "__main__":
    tok = admin_token()
    files = sys.argv[1:] or sorted(f for f in glob.glob(os.path.join(ROOT, "sample-docs", "*")) if os.path.isfile(f))
    for f in files:
        s, r = upload(f, tok)
        ing = r.get("ingestion", {}) if isinstance(r, dict) else {}
        res = (ing.get("results") or [{}])[0]
        print(f"{os.path.basename(f):40s} http={s} blob={r.get('status') if isinstance(r, dict) else r} "
              f"ingest={res.get('status')} chunks={res.get('chunks')}")
    s, stats = request("GET", "/api/ai/vector-stats", token=tok)
    print("\nVector DB:", json.dumps(stats, indent=2))
