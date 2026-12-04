"""Notification-service event mapping (no broker needed)."""
import importlib.util
import os
import sys
import tempfile
from pathlib import Path

SVC = Path(__file__).resolve().parents[1] / "services" / "notification-service"


def load():
    os.environ["DISABLE_CONSUMER"] = "1"
    os.environ["DATABASE_URL"] = f"sqlite:///{tempfile.mkdtemp()}/n.db"
    sys.path.insert(0, str(SVC))
    spec = importlib.util.spec_from_file_location("notif_app", SVC / "app.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    sys.path.remove(str(SVC))
    return m


def test_transfer_event_creates_sender_and_receiver_notifications_once():
    m = load()
    evt = {"event_type": "transfer.completed", "request_id": "r1", "user_id": 1, "to_user_id": 2,
           "from_account_id": 10, "to_account_id": 20, "amount": "250.00"}
    m.handle(evt, "cid-1")
    m.handle(evt, "cid-1")  # redelivery is ignored
    from sqlalchemy.orm import Session
    with Session(m.engine) as s:
        rows = s.query(m.Notification).all()
    assert sorted(r.user_id for r in rows) == [1, 2] and all(r.correlation_id == "cid-1" for r in rows)


def test_login_event():
    m = load()
    assert m.build_notifications({"event_type": "user.login", "user_id": 5, "occurred_at": "t"})[0][1] == 5
