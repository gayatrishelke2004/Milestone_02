import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AI = ROOT / "services" / "ai-assistant-service"
os.environ.setdefault("AI_AUDIT_DB", os.path.join(tempfile.mkdtemp(), "audit.db"))
os.environ.setdefault("JWT_SECRET", "test-secret")
os.environ.setdefault("INTERNAL_API_KEY", "test-internal")
os.environ.setdefault("PROMPTS_DIR", str(ROOT / "prompts"))
sys.path.insert(0, str(AI))
