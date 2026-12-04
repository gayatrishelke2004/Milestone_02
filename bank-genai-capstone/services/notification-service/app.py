"""notification-service: consumes events from RabbitMQ (transfer.completed,
user.login) and records notifications. Own data store: SQLite file on a volume.
Consumption is asynchronous: publishers never wait for this service."""
import json
import os
import threading
import time
from datetime import datetime, timezone

from fastapi import Depends, FastAPI, Query
from sqlalchemy import DateTime, Integer, String, Text, create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from common import correlation_id_var, health_payload, install, log_event, principal

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./notifications.db")
RABBITMQ_URL = os.getenv("RABBITMQ_URL", "amqp://bank:bank@rabbitmq:5672/")
QUEUE = "bank.events"
engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {})
consumer_state = {"connected": False, "consumed": 0}


class Base(DeclarativeBase):
    pass


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_key: Mapped[str] = mapped_column(String(200), unique=True)  # de-duplicates redelivered events
    user_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    event_type: Mapped[str] = mapped_column(String(50))
    channel: Mapped[str] = mapped_column(String(20), default="IN_APP")
    message: Mapped[str] = mapped_column(String(500))
    payload: Mapped[str] = mapped_column(Text)
    correlation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


Base.metadata.create_all(engine)
app = FastAPI(title="Notification Service")
install(app)


@app.get("/health")
def health():
    return health_payload(broker_connected=consumer_state["connected"], consumed=consumer_state["consumed"])


@app.get("/notifications")
def list_notifications(limit: int = Query(default=50, ge=1, le=500), p: dict = Depends(principal)):
    with Session(engine) as s:
        q = select(Notification).order_by(Notification.id.desc()).limit(limit)
        if p.get("role") != "ADMIN":
            q = q.where(Notification.user_id == p["user_id"])
        rows = s.scalars(q).all()
    return [{"id": r.id, "user_id": r.user_id, "event_type": r.event_type, "channel": r.channel, "message": r.message,
             "correlation_id": r.correlation_id, "created_at": r.created_at.isoformat(), "payload": json.loads(r.payload)}
            for r in rows]


def build_notifications(evt: dict) -> list[tuple[str, int | None, str]]:
    """Return (event_key, user_id, message) tuples for an event."""
    et = evt.get("event_type")
    if et == "transfer.completed":
        rid, amt = evt.get("request_id"), evt.get("amount")
        out = [(f"{rid}:debit", evt.get("user_id"),
                f"Transfer of {amt} from account {evt.get('from_account_id')} to account {evt.get('to_account_id')} completed.")]
        if evt.get("to_user_id"):
            out.append((f"{rid}:credit", evt.get("to_user_id"),
                        f"You received {amt} into account {evt.get('to_account_id')}."))
        return out
    if et == "user.login":
        return [(f"login:{evt.get('user_id')}:{evt.get('occurred_at')}", evt.get("user_id"),
                 "New login to your account. If this was not you, contact the bank.")]
    return [(f"{et}:{json.dumps(evt, sort_keys=True)[:150]}", evt.get("user_id"), f"Event {et}")]


def handle(evt: dict, cid: str | None):
    with Session(engine) as s:
        for key, uid, msg in build_notifications(evt):
            s.add(Notification(event_key=key, user_id=uid, event_type=evt.get("event_type", "unknown"),
                               message=msg, payload=json.dumps(evt), correlation_id=cid))
            try:
                s.commit()
            except IntegrityError:
                s.rollback()  # duplicate delivery -> ignore


def consume_forever():
    import pika
    while True:
        try:
            conn = pika.BlockingConnection(pika.URLParameters(RABBITMQ_URL))
            ch = conn.channel()
            ch.queue_declare(queue=QUEUE, durable=True)
            ch.basic_qos(prefetch_count=10)
            consumer_state["connected"] = True
            log_event("consumer connected", queue=QUEUE)

            def callback(channel, method, props, body):
                cid = (props.headers or {}).get("correlation_id") if props else None
                token = correlation_id_var.set(cid or "-")
                try:
                    evt = json.loads(body)
                    handle(evt, cid)
                    consumer_state["consumed"] += 1
                    log_event("notification recorded", event_type=evt.get("event_type"))
                    channel.basic_ack(method.delivery_tag)
                except Exception as exc:
                    log_event("bad event dropped", error=repr(exc))
                    channel.basic_nack(method.delivery_tag, requeue=False)
                finally:
                    correlation_id_var.reset(token)

            ch.basic_consume(QUEUE, callback)
            ch.start_consuming()
        except Exception as exc:
            consumer_state["connected"] = False
            log_event("consumer disconnected, retrying in 5s", error=repr(exc))
            time.sleep(5)


if os.getenv("DISABLE_CONSUMER") != "1":
    threading.Thread(target=consume_forever, daemon=True).start()
