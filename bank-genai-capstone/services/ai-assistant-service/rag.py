"""RAG pipeline.
Ingestion: Azure Blob (container bank-policies) -> text extraction per page ->
token-based chunking with overlap -> Azure OpenAI embeddings -> Qdrant.
Re-ingestion: a blob whose ETag is unchanged is skipped; a changed blob has its
old points deleted before the new ones are written, and point IDs are
deterministic (uuid5 of blob path + chunk index) so nothing is duplicated.
Query: embed question -> top-k cosine search -> similarity threshold."""
import io
import os
import uuid
from datetime import datetime, timezone

import llm
from common import log_event

QDRANT_URL = os.getenv("QDRANT_URL", "http://qdrant:6333")
COLLECTION = os.getenv("QDRANT_COLLECTION", "bank_policies")
CONTAINER = os.getenv("AZURE_STORAGE_CONTAINER", "bank-policies")
CHUNK_TOKENS = int(os.getenv("RAG_CHUNK_TOKENS", "600"))
CHUNK_OVERLAP = int(os.getenv("RAG_CHUNK_OVERLAP", "100"))
ENCODING = os.getenv("TOKENIZER_ENCODING", "o200k_base")  # tokenizer of the gpt-4o / gpt-5 families
EMBED_BATCH = 16
_NS = uuid.UUID("6f1c3c8e-5d1a-4c55-9a43-6a3c7e2b9b10")

_enc = None


class _FallbackEncoder:
    """Used only if the tiktoken vocabulary cannot be loaded (e.g. offline tests).
    Splits on whitespace; one 'token' per word piece, which slightly under-counts."""
    import re as _re
    _pat = _re.compile(r"\S+\s*")

    def encode(self, text):
        return self._pat.findall(text)

    def decode(self, toks):
        return "".join(toks)


def encoder():
    global _enc
    if _enc is None:
        try:
            import tiktoken
            _enc = tiktoken.get_encoding(ENCODING)
        except Exception as exc:  # pragma: no cover - depends on network/cache
            log_event("tiktoken unavailable, using whitespace fallback tokenizer", error=repr(exc)[:200])
            _enc = _FallbackEncoder()
    return _enc


def count_tokens(text: str) -> int:
    return len(encoder().encode(text))


# ------------------------------------------------------------------ extraction
def extract_pages(name: str, data: bytes) -> list[tuple[int, str]]:
    ext = os.path.splitext(name)[1].lower()
    if ext == ".pdf":
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(data))
        return [(i + 1, (pg.extract_text() or "").strip()) for i, pg in enumerate(reader.pages)]
    if ext == ".docx":
        import docx
        d = docx.Document(io.BytesIO(data))
        # DOCX has no fixed pages; explicit page breaks start a new "page", otherwise page 1.
        pages, cur = [], []
        for para in d.paragraphs:
            if 'w:br w:type="page"' in para._p.xml or "lastRenderedPageBreak" in para._p.xml:
                if cur:
                    pages.append("\n".join(cur))
                cur = []
            if para.text.strip():
                cur.append(para.text.strip())
        for table in d.tables:
            for row in table.rows:
                cur.append(" | ".join(c.text.strip() for c in row.cells))
        if cur:
            pages.append("\n".join(cur))
        return [(i + 1, t) for i, t in enumerate(pages)]
    text = data.decode("utf-8", errors="replace")
    # TXT: a form-feed character marks a page break
    return [(i + 1, t.strip()) for i, t in enumerate(text.split("\f"))]


def chunk_text(text: str, size: int = CHUNK_TOKENS, overlap: int = CHUNK_OVERLAP) -> list[str]:
    if overlap >= size:
        raise ValueError("overlap must be smaller than chunk size")
    toks = encoder().encode(text)
    if not toks:
        return []
    out, step = [], size - overlap
    for start in range(0, len(toks), step):
        out.append(encoder().decode(toks[start:start + size]).strip())
        if start + size >= len(toks):
            break
    return [c for c in out if c]


# ------------------------------------------------------------------ vector store
def qdrant():
    from qdrant_client import QdrantClient
    return QdrantClient(url=QDRANT_URL, timeout=30)


def _ensure_collection(q, name: str, dim: int):
    from qdrant_client.http import models
    if not q.collection_exists(name):
        q.create_collection(name, vectors_config=models.VectorParams(size=dim, distance=models.Distance.COSINE))
        q.create_payload_index(name, "blob_path", models.PayloadSchemaType.KEYWORD)
        log_event("qdrant collection created", collection=name, dim=dim)


def _blob_filter(blob_path: str):
    from qdrant_client.http import models
    return models.Filter(must=[models.FieldCondition(key="blob_path", match=models.MatchValue(value=blob_path))])


def _indexed_etag(q, collection: str, blob_path: str):
    if not q.collection_exists(collection):
        return None
    pts, _ = q.scroll(collection, scroll_filter=_blob_filter(blob_path), limit=1, with_payload=["etag"])
    return pts[0].payload.get("etag") if pts else None


def container_client():
    conn = os.getenv("AZURE_STORAGE_CONNECTION_STRING")
    if not conn:
        raise llm.AIUnavailable("AZURE_STORAGE_CONNECTION_STRING is not configured")
    from azure.storage.blob import BlobServiceClient
    return BlobServiceClient.from_connection_string(conn).get_container_client(CONTAINER)


def ingest(blob_path: str | None = None, collection: str = COLLECTION, chunk_tokens: int = CHUNK_TOKENS,
           chunk_overlap: int = CHUNK_OVERLAP, force: bool = False) -> dict:
    from qdrant_client.http import models
    cc, q = container_client(), qdrant()
    blobs = [cc.get_blob_client(blob_path).get_blob_properties()] if blob_path else list(cc.list_blobs(include=["metadata"]))
    usage, report = llm.Usage(), []
    for b in blobs:
        etag = (b.etag or "").strip('"')
        entry = {"blob_path": b.name, "etag": etag}
        try:
            if not force and _indexed_etag(q, collection, b.name) == etag:
                entry.update(status="unchanged", chunks=0)
                report.append(entry)
                log_event("ingestion skipped (unchanged)", blob_path=b.name)
                continue
            data = cc.download_blob(b.name).readall()
            md = b.metadata or {}
            doc_name = md.get("document_name", b.name)
            upload_date = md.get("uploaded_at") or (b.last_modified.isoformat() if b.last_modified else None)
            chunks = []
            for page, text in extract_pages(b.name, data):
                for c in chunk_text(text, chunk_tokens, chunk_overlap):
                    chunks.append((page, c))
            if not chunks:
                entry.update(status="empty", chunks=0)
                report.append(entry)
                continue
            vectors = []
            for i in range(0, len(chunks), EMBED_BATCH):
                vectors += llm.embed([c for _, c in chunks[i:i + EMBED_BATCH]], usage)
            _ensure_collection(q, collection, len(vectors[0]))
            q.delete(collection, points_selector=models.FilterSelector(filter=_blob_filter(b.name)))  # replace old version
            now = datetime.now(timezone.utc).isoformat()
            points = []
            for idx, ((page, text), vec) in enumerate(zip(chunks, vectors)):
                chunk_id = f"{b.name}#p{page}#c{idx}"
                points.append(models.PointStruct(
                    id=str(uuid.uuid5(_NS, f"{b.name}:{idx}")), vector=vec,
                    payload={"document_name": doc_name, "blob_path": b.name, "container": CONTAINER, "page": page,
                             "chunk_id": chunk_id, "chunk_index": idx, "upload_date": upload_date, "indexed_at": now,
                             "etag": etag, "chunk_tokens": chunk_tokens, "chunk_overlap": chunk_overlap,
                             "token_count": count_tokens(text), "text": text}))
            q.upsert(collection, points=points)
            entry.update(status="indexed", chunks=len(points), pages=len({p for p, _ in chunks}))
            log_event("ingestion indexed", blob_path=b.name, chunks=len(points), collection=collection)
        except llm.AIUnavailable:
            raise
        except Exception as exc:
            entry.update(status="failed", error=f"{exc.__class__.__name__}: {exc}"[:300])
            log_event("ingestion failed", blob_path=b.name, error=str(exc))
        report.append(entry)
    return {"collection": collection, "chunk_tokens": chunk_tokens, "chunk_overlap": chunk_overlap,
            "blobs": len(blobs), "results": report, "embedding_tokens": usage.embedding_tokens,
            "total_points": collection_count(collection)}


def collection_count(collection: str = COLLECTION) -> int:
    q = qdrant()
    return q.count(collection, exact=True).count if q.collection_exists(collection) else 0


def stats(collection: str = COLLECTION) -> dict:
    q = qdrant()
    if not q.collection_exists(collection):
        return {"collection": collection, "exists": False, "points": 0, "documents": {}}
    per_doc, offset = {}, None
    while True:
        pts, offset = q.scroll(collection, limit=256, offset=offset, with_payload=["blob_path", "upload_date", "indexed_at"])
        for p in pts:
            d = per_doc.setdefault(p.payload["blob_path"], {"chunks": 0, "upload_date": p.payload.get("upload_date"),
                                                             "indexed_at": p.payload.get("indexed_at")})
            d["chunks"] += 1
        if offset is None:
            break
    info = q.get_collection(collection)
    return {"collection": collection, "exists": True, "points": sum(d["chunks"] for d in per_doc.values()),
            "vector_size": info.config.params.vectors.size, "distance": str(info.config.params.vectors.distance),
            "documents": per_doc}


def retrieve(question: str, usage: llm.Usage, top_k: int, threshold: float, collection: str = COLLECTION):
    """Returns (passing_hits, all_hits). Each hit: dict with score + payload."""
    vec = llm.embed([question], usage)[0]
    q = qdrant()
    if not q.collection_exists(collection):
        return [], []
    res = q.query_points(collection, query=vec, limit=top_k, with_payload=True).points
    hits = [{"score": round(float(r.score), 4), **r.payload} for r in res]
    return [h for h in hits if h["score"] >= threshold], hits
