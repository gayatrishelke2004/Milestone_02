"""transaction-service: deposit, withdraw, transfer, statement.
Own data store: PostgreSQL database transaction_db (tables operations, entries).

Idempotency: every operation has a request_id (UNIQUE). Replaying a request_id
returns the stored result; account-service is also idempotent on the same key,
so a retry after a timeout can never double-debit.
Events: completed transfers are published to RabbitMQ (transfer.completed).
An outbox loop re-publishes any event that could not be sent, so the transfer
API never waits on notification-service.
"""
import json
import os
import threading
import time
import uuid
from datetime import date, datetime, time as dtime, timedelta, timezone
from decimal import Decimal

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import Boolean, DateTime, Integer, Numeric, String, Text, create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from common import call_service, health_payload, install, log_event, principal, raise_for_upstream
from events import publish

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./transaction.db")
ACCOUNT_URL = os.getenv("ACCOUNT_SERVICE_URL", "http://account-service:8000")
engine = create_engine(DATABASE_URL, pool_pre_ping=True,
                       connect_args={"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {})


def utcnow():
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Operation(Base):
    __tablename__ = "operations"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    request_id: Mapped[str] = mapped_column(String(100), unique=True, index=True)
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    op_type: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20), default="PENDING")
    payload: Mapped[str] = mapped_column(Text)
    result: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    event_published: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Entry(Base):
    """One line on an account statement."""
    __tablename__ = "entries"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(Integer, index=True)
    owner_user_id: Mapped[int] = mapped_column(Integer, index=True)
    request_id: Mapped[str] = mapped_column(String(100), index=True)
    entry_type: Mapped[str] = mapped_column(String(20))  # DEPOSIT | WITHDRAWAL | TRANSFER_OUT | TRANSFER_IN
    amount: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    balance_after: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    counterparty_account_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


Base.metadata.create_all(engine)
app = FastAPI(title="Transaction Service")
install(app)


def db():
    with Session(engine) as s:
        yield s


class CashIn(BaseModel):
    account_id: int
    amount: Decimal = Field(gt=0, max_digits=16, decimal_places=2)
    request_id: str | None = Field(default=None, max_length=100)
    description: str | None = Field(default=None, max_length=255)


class TransferIn(BaseModel):
    request_id: str = Field(min_length=1, max_length=100, description="Client-generated idempotency key")
    from_account_id: int
    to_account_id: int | None = None
    to_account_number: str | None = None
    amount: Decimal = Field(gt=0, max_digits=16, decimal_places=2)
    description: str | None = Field(default=None, max_length=255)

    @model_validator(mode="after")
    def _dest(self):
        if not self.to_account_id and not self.to_account_number:
            raise ValueError("to_account_id or to_account_number is required")
        return self


@app.get("/health")
def health():
    return health_payload()


# ---------------------------------------------------------------- helpers
def _start(s: Session, request_id: str, user_id: int, op_type: str, payload: dict):
    """Insert a PENDING operation or return the existing one for this request_id."""
    existing = s.scalar(select(Operation).where(Operation.request_id == request_id))
    if existing:
        if existing.user_id != user_id or existing.op_type != op_type:
            raise HTTPException(409, "request_id was already used for a different operation")
        return existing, False
    op = Operation(request_id=request_id, user_id=user_id, op_type=op_type, payload=json.dumps(payload, default=str))
    s.add(op)
    try:
        s.commit()
    except IntegrityError:
        s.rollback()
        return s.scalar(select(Operation).where(Operation.request_id == request_id)), False
    s.refresh(op)
    return op, True


def _replay_or_fail(op: Operation):
    if op.status == "COMPLETED":
        res = json.loads(op.result)
        res["idempotent_replay"] = True
        return res
    if op.status == "FAILED":
        err = json.loads(op.error)
        raise HTTPException(err["status"], err["message"])
    return None  # PENDING -> safe to (re)drive, account-service is idempotent


def _fail(s: Session, op: Operation, status: int, message: str):
    op.status, op.error = "FAILED", json.dumps({"status": status, "message": message})
    s.commit()
    raise HTTPException(status, message)


def _call_accounts(s: Session, op: Operation, path: str, body: dict) -> dict:
    try:
        r = call_service("POST", f"{ACCOUNT_URL}{path}", json=body)
    except HTTPException:
        raise HTTPException(503, "Account service unavailable; retry with the same request_id")
    if 400 <= r.status_code < 500:
        try:
            msg = r.json()["error"]["message"]
        except Exception:
            msg = r.text
        _fail(s, op, r.status_code, msg)
    raise_for_upstream(r)
    return r.json()


def _cash(kind: str, data: CashIn, p: dict, s: Session):
    request_id = data.request_id or str(uuid.uuid4())
    op, _ = _start(s, request_id, p["user_id"], kind, data.model_dump())
    if (res := _replay_or_fail(op)):
        return res
    r = _call_accounts(s, op, "/internal/postings", {"request_id": request_id, "user_id": p["user_id"],
                                                    "account_id": data.account_id, "kind": kind, "amount": str(data.amount)})
    s.add(Entry(account_id=data.account_id, owner_user_id=p["user_id"], request_id=request_id, entry_type=kind,
                amount=data.amount, balance_after=Decimal(r["balance_after"]), description=data.description))
    result = {"request_id": request_id, "status": "COMPLETED", "type": kind, "account_id": data.account_id,
              "amount": str(data.amount), "balance": r["balance_after"]}
    op.status, op.result = "COMPLETED", json.dumps(result)
    s.commit()
    return result


# ---------------------------------------------------------------- public API
@app.post("/transactions/deposit")
def deposit(data: CashIn, p: dict = Depends(principal), s: Session = Depends(db)):
    return _cash("DEPOSIT", data, p, s)


@app.post("/transactions/withdraw")
def withdraw(data: CashIn, p: dict = Depends(principal), s: Session = Depends(db)):
    return _cash("WITHDRAWAL", data, p, s)


@app.post("/transactions/transfer")
def transfer(data: TransferIn, p: dict = Depends(principal), s: Session = Depends(db),
             idempotency_key: str | None = Header(default=None)):
    request_id = idempotency_key or data.request_id
    op, _ = _start(s, request_id, p["user_id"], "TRANSFER", data.model_dump())
    if (res := _replay_or_fail(op)):
        return res
    to_id = data.to_account_id
    if not to_id:
        r = call_service("GET", f"{ACCOUNT_URL}/internal/accounts/by-number/{data.to_account_number}")
        if r.status_code == 404:
            _fail(s, op, 404, "Destination account number not found")
        raise_for_upstream(r)
        to_id = r.json()["id"]
    r = _call_accounts(s, op, "/internal/transfers", {"request_id": request_id, "user_id": p["user_id"],
                                                     "from_account_id": data.from_account_id, "to_account_id": to_id,
                                                     "amount": str(data.amount)})
    s.add_all([
        Entry(account_id=data.from_account_id, owner_user_id=p["user_id"], request_id=request_id, entry_type="TRANSFER_OUT",
              amount=data.amount, balance_after=Decimal(r["source_balance_after"]), counterparty_account_id=to_id,
              description=data.description),
        Entry(account_id=to_id, owner_user_id=r["to_owner_user_id"], request_id=request_id, entry_type="TRANSFER_IN",
              amount=data.amount, balance_after=Decimal(r["destination_balance_after"]),
              counterparty_account_id=data.from_account_id, description=data.description),
    ])
    result = {"request_id": request_id, "status": "COMPLETED", "type": "TRANSFER", "from_account_id": data.from_account_id,
              "to_account_id": to_id, "amount": str(data.amount), "from_balance": r["source_balance_after"]}
    op.status, op.result = "COMPLETED", json.dumps(result)
    s.commit()
    event = {"event_type": "transfer.completed", "request_id": request_id, "user_id": p["user_id"],
             "to_user_id": r["to_owner_user_id"], "from_account_id": data.from_account_id, "to_account_id": to_id,
             "amount": str(data.amount), "occurred_at": utcnow().isoformat()}
    if publish(event):  # fire-and-forget; outbox loop retries on failure
        op.event_published = True
        s.commit()
    return result


def _check_owner(account_id: int, p: dict):
    r = call_service("GET", f"{ACCOUNT_URL}/internal/accounts/{account_id}")
    raise_for_upstream(r)
    if r.json()["owner_user_id"] != p["user_id"] and p.get("role") != "ADMIN":
        raise HTTPException(403, "You do not have access to this account")
    return r.json()


def _entry(e: Entry):
    sign = "-" if e.entry_type in ("WITHDRAWAL", "TRANSFER_OUT") else "+"
    return {"id": e.id, "date": e.created_at.isoformat(), "type": e.entry_type, "amount": f"{sign}{e.amount}",
            "running_balance": str(e.balance_after), "counterparty_account_id": e.counterparty_account_id,
            "description": e.description, "request_id": e.request_id}


@app.get("/transactions/statement/{account_id}")
def statement(account_id: int, from_date: date | None = Query(default=None), to_date: date | None = Query(default=None),
              p: dict = Depends(principal), s: Session = Depends(db)):
    acct = _check_owner(account_id, p)
    q = select(Entry).where(Entry.account_id == account_id)
    if from_date:
        q = q.where(Entry.created_at >= datetime.combine(from_date, dtime.min, tzinfo=timezone.utc))
    if to_date:
        q = q.where(Entry.created_at < datetime.combine(to_date + timedelta(days=1), dtime.min, tzinfo=timezone.utc))
    rows = s.scalars(q.order_by(Entry.created_at.desc(), Entry.id.desc())).all()
    return {"account_id": account_id, "account_number": acct["account_number"], "currency": acct["currency"],
            "from_date": from_date, "to_date": to_date, "current_balance": acct["balance"],
            "count": len(rows), "transactions": [_entry(e) for e in rows]}


@app.get("/transactions/recent")
def recent(account_id: int, limit: int = Query(default=5, ge=1, le=50),
           p: dict = Depends(principal), s: Session = Depends(db)):
    """Used by ai-assistant-service's get_recent_transactions tool (with the caller's own token)."""
    _check_owner(account_id, p)
    rows = s.scalars(select(Entry).where(Entry.account_id == account_id)
                     .order_by(Entry.created_at.desc(), Entry.id.desc()).limit(limit)).all()
    return {"account_id": account_id, "transactions": [_entry(e) for e in rows]}


# ---------------------------------------------------------------- outbox
def _outbox_loop():
    while True:
        time.sleep(10)
        try:
            with Session(engine) as s:
                for op in s.scalars(select(Operation).where(Operation.op_type == "TRANSFER", Operation.status == "COMPLETED",
                                                           Operation.event_published == False).limit(20)).all():  # noqa: E712
                    res = json.loads(op.result)
                    if publish({"event_type": "transfer.completed", "request_id": op.request_id, "user_id": op.user_id,
                                "from_account_id": res["from_account_id"], "to_account_id": res["to_account_id"],
                                "amount": res["amount"], "occurred_at": op.created_at.isoformat(), "redelivered": True}):
                        op.event_published = True
                s.commit()
        except Exception as exc:
            log_event("outbox loop error", error=str(exc))


if os.getenv("DISABLE_OUTBOX") != "1":
    threading.Thread(target=_outbox_loop, daemon=True).start()
