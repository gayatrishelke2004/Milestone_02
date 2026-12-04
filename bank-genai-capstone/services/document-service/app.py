"""document-service (ADMIN only): upload, list and fetch bank policy documents.
Own data store: Azure Blob Storage container `bank-policies` (metadata is kept
as blob metadata, so there is no separate database).
After an upload it asks ai-assistant-service to (re-)ingest that blob."""
import hashlib
import os
import re
from datetime import datetime, timezone

from fastapi import Depends, FastAPI, File, HTTPException, Query, UploadFile
from fastapi.responses import Response

from common import admin, call_service, health_payload, install, log_event, raise_for_upstream

CONTAINER = os.getenv("AZURE_STORAGE_CONTAINER", "bank-policies")
AI_URL = os.getenv("AI_ASSISTANT_SERVICE_URL", "http://ai-assistant-service:8000")
MAX_BYTES = int(os.getenv("DOCUMENT_MAX_BYTES", str(10 * 1024 * 1024)))
ALLOWED = {".pdf": "application/pdf", ".txt": "text/plain",
           ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}

app = FastAPI(title="Document Service")
install(app)


def container_client():
    conn = os.getenv("AZURE_STORAGE_CONNECTION_STRING")
    if not conn:
        raise HTTPException(503, "AZURE_STORAGE_CONNECTION_STRING is not configured")
    from azure.storage.blob import BlobServiceClient
    cc = BlobServiceClient.from_connection_string(conn).get_container_client(CONTAINER)
    if not cc.exists():
        cc.create_container()
    return cc


def safe_name(name: str) -> str:
    base = os.path.basename(name or "document.txt")
    return re.sub(r"[^A-Za-z0-9._-]", "-", base).strip("-") or "document.txt"


def describe(b) -> dict:
    md = b.metadata or {}
    return {"blob_path": b.name, "document_name": md.get("document_name", b.name), "size_bytes": b.size,
            "uploaded_at": md.get("uploaded_at"), "uploaded_by": md.get("uploaded_by"),
            "sha256": md.get("sha256"), "etag": b.etag.strip('"') if b.etag else None,
            "last_modified": b.last_modified.isoformat() if b.last_modified else None}


@app.get("/health")
def health():
    return health_payload(container=CONTAINER, azure_storage_configured=bool(os.getenv("AZURE_STORAGE_CONNECTION_STRING")))


@app.post("/documents", status_code=201)
async def upload(file: UploadFile = File(...), ingest: bool = Query(default=True), p: dict = Depends(admin)):
    name = safe_name(file.filename)
    ext = os.path.splitext(name)[1].lower()
    if ext not in ALLOWED:
        raise HTTPException(400, f"Unsupported file type '{ext}'. Allowed: PDF, DOCX, TXT")
    content = await file.read()
    if not content:
        raise HTTPException(400, "File is empty")
    if len(content) > MAX_BYTES:
        raise HTTPException(413, f"File exceeds {MAX_BYTES} bytes")
    digest = hashlib.sha256(content).hexdigest()
    cc = container_client()
    blob = cc.get_blob_client(name)
    status = "uploaded"
    try:
        if blob.exists():
            if (blob.get_blob_properties().metadata or {}).get("sha256") == digest:
                status = "unchanged"
            else:
                status = "replaced"
        if status != "unchanged":
            from azure.storage.blob import ContentSettings
            blob.upload_blob(content, overwrite=True, content_settings=ContentSettings(content_type=ALLOWED[ext]),
                             metadata={"document_name": name, "sha256": digest, "uploaded_by": str(p["user_id"]),
                                       "uploaded_at": datetime.now(timezone.utc).isoformat()})
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(503, f"Blob upload failed: {exc.__class__.__name__}")
    log_event("document uploaded", blob_path=name, status=status, bytes=len(content))
    result = {"blob_path": name, "container": CONTAINER, "status": status, "sha256": digest, "size_bytes": len(content)}
    if ingest:
        r = call_service("POST", f"{AI_URL}/internal/ingest", json={"blob_path": name}, timeout=180)
        result["ingestion"] = r.json() if r.status_code < 400 else {"status": "failed", "http_status": r.status_code,
                                                                     "detail": r.text[:300]}
    return result


@app.get("/documents")
def list_documents(_: dict = Depends(admin)):
    cc = container_client()
    docs = [describe(b) for b in cc.list_blobs(include=["metadata"])]
    return {"container": CONTAINER, "count": len(docs), "documents": docs}


@app.get("/documents/{blob_path}")
def fetch(blob_path: str, _: dict = Depends(admin)):
    blob = container_client().get_blob_client(safe_name(blob_path))
    if not blob.exists():
        raise HTTPException(404, "Document not found")
    data = blob.download_blob().readall()
    ext = os.path.splitext(blob_path)[1].lower()
    return Response(content=data, media_type=ALLOWED.get(ext, "application/octet-stream"),
                    headers={"Content-Disposition": f'attachment; filename="{safe_name(blob_path)}"'})


@app.post("/documents/ingest")
def ingest_all(_: dict = Depends(admin)):
    """Re-ingest every blob; unchanged blobs are skipped by the AI service."""
    r = call_service("POST", f"{AI_URL}/internal/ingest", json={}, timeout=600)
    raise_for_upstream(r)
    return r.json()
