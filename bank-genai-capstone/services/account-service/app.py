"""account-service: open account, view balance, list accounts.
Own data store: PostgreSQL database account_db (tables accounts, postings).

Balances are only changed through the internal posting/transfer endpoints that
transaction-service calls. Each change is recorded in `postings` under a unique
request_id in the SAME database transaction as the balance update, so:
  * a transfer debits and credits atomically (both rows locked, one commit)
  * replaying a request_id never applies the change twice
"""
import json
import os
import secrets
from datetime import datetime
from decimal import Decimal

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import DateTime, Integer, Numeric, String, Text, create_engine, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from common import call_service, health_payload, install, internal_only, log_event, principal

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./account.db")
CUSTOMER_URL = os.getenv("CUSTOMER_SERVICE_URL", "http://customer-service:8000")
REQUIRE_PROFILE = os.getenv("REQUIRE_CUSTOMER_PROFILE", "true").lower() == "true"
engine = create_engine(DATABASE_URL, pool_pre_ping=True,
                       connect_args={"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {})


class Base(DeclarativeBase):
    pass


class Account(Base):
    __tablename__ = "accounts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_user_id: Mapped[int] = mapped_column(Integer, index=True)
    account_number: Mapped[str] = mapped_column(String(20), unique=True, index=True)
    account_type: Mapped[str] = mapped_column(String(10))
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    balance: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=Decimal("0.00"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Posting(Base):
    """Idempotency + audit record of every balance change."""
    __tablename__ = "postings"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    request_id: Mapped[str] = mapped_column(String(100), unique=True, index=True)
    kind: Mapped[str] = mapped_column(String(20))
    result: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


Base.metadata.create_all(engine)
app = FastAPI(title="Account Service")
install(app)


def db():
    with Session(engine) as s:
        yield s


def out(a: Account):
    return {"id": a.id, "account_number": a.account_number, "account_type": a.account_type,
            "currency": a.currency, "balance": str(a.balance), "owner_user_id": a.owner_user_id,
            "created_at": a.created_at}


class OpenAccount(BaseModel):
    account_type: str = Field(pattern="^(SAVINGS|CURRENT)$", description="SAVINGS or CURRENT")
    currency: str = Field(default="INR", min_length=3, max_length=3)


class PostingIn(BaseModel):
    request_id: str = Field(min_length=1, max_length=100)
    user_id: int
    account_id: int
    kind: str = Field(pattern="^(DEPOSIT|WITHDRAWAL)$")
    amount: Decimal = Field(gt=0, max_digits=16, decimal_places=2)


class TransferIn(BaseModel):
    request_id: str = Field(min_length=1, max_length=100)
    user_id: int
    from_account_id: int
    to_account_id: int
    amount: Decimal = Field(gt=0, max_digits=16, decimal_places=2)


@app.get("/health")
def health():
    return health_payload()


@app.post("/accounts", status_code=201)
def open_account(data: OpenAccount, p: dict = Depends(principal), s: Session = Depends(db)):
    if REQUIRE_PROFILE:
        r = call_service("GET", f"{CUSTOMER_URL}/internal/customers/{p['user_id']}")
        if r.status_code == 404:
            raise HTTPException(400, "Create a customer profile (POST /api/customers) before opening an account")
        if r.status_code >= 400:
            raise HTTPException(503, "Customer service could not confirm the profile")
    for _ in range(5):
        a = Account(owner_user_id=p["user_id"], account_number="50" + "".join(secrets.choice("0123456789") for _ in range(10)),
                    account_type=data.account_type, currency=data.currency.upper(), balance=Decimal("0.00"))
        s.add(a)
        try:
            s.commit()
            s.refresh(a)
            log_event("account opened", account_id=a.id, user_id=p["user_id"], account_type=a.account_type)
            return out(a)
        except IntegrityError:
            s.rollback()
    raise HTTPException(503, "Could not generate a unique account number, retry")


@app.get("/accounts")
def list_accounts(p: dict = Depends(principal), s: Session = Depends(db)):
    rows = s.scalars(select(Account).where(Account.owner_user_id == p["user_id"]).order_by(Account.id)).all()
    return [out(a) for a in rows]


def _owned(s: Session, account_id: int, user_id: int, role: str | None = None) -> Account:
    a = s.get(Account, account_id)
    if not a:
        raise HTTPException(404, "Account not found")
    if a.owner_user_id != user_id and role != "ADMIN":
        raise HTTPException(403, "You do not have access to this account")
    return a


@app.get("/accounts/{account_id}")
def get_account(account_id: int, p: dict = Depends(principal), s: Session = Depends(db)):
    return out(_owned(s, account_id, p["user_id"], p.get("role")))


@app.get("/accounts/{account_id}/balance")
def balance(account_id: int, p: dict = Depends(principal), s: Session = Depends(db)):
    a = _owned(s, account_id, p["user_id"], p.get("role"))
    return {"account_id": a.id, "account_number": a.account_number, "balance": str(a.balance), "currency": a.currency}


# ------------- internal endpoints (transaction-service only; blocked at gateway) -------------
def _replay(s: Session, request_id: str):
    prior = s.scalar(select(Posting).where(Posting.request_id == request_id))
    if prior:
        res = json.loads(prior.result)
        res["idempotent_replay"] = True
        return res
    return None


@app.get("/internal/accounts/by-number/{account_number}", dependencies=[Depends(internal_only)])
def internal_by_number(account_number: str, s: Session = Depends(db)):
    a = s.scalar(select(Account).where(Account.account_number == account_number))
    if not a:
        raise HTTPException(404, "Destination account number not found")
    return out(a)


@app.get("/internal/accounts/{account_id}", dependencies=[Depends(internal_only)])
def internal_account(account_id: int, s: Session = Depends(db)):
    a = s.get(Account, account_id)
    if not a:
        raise HTTPException(404, "Account not found")
    return out(a)


@app.post("/internal/postings", dependencies=[Depends(internal_only)])
def internal_posting(data: PostingIn, s: Session = Depends(db)):
    if (prior := _replay(s, data.request_id)):
        return prior
    a = s.execute(select(Account).where(Account.id == data.account_id).with_for_update()).scalar_one_or_none()
    if not a:
        raise HTTPException(404, "Account not found")
    if a.owner_user_id != data.user_id:
        raise HTTPException(403, "You do not have access to this account")
    if data.kind == "WITHDRAWAL":
        if a.balance < data.amount:
            raise HTTPException(409, f"Insufficient funds: available balance is {a.balance}, requested {data.amount}")
        a.balance = a.balance - data.amount
    else:
        a.balance = a.balance + data.amount
    result = {"request_id": data.request_id, "kind": data.kind, "account_id": a.id,
              "amount": str(data.amount), "balance_after": str(a.balance)}
    s.add(Posting(request_id=data.request_id, kind=data.kind, result=json.dumps(result)))
    try:
        s.commit()
    except IntegrityError:  # concurrent duplicate: the other request won, nothing applied twice
        s.rollback()
        return _replay(s, data.request_id)
    log_event("posting applied", **result)
    return result


@app.post("/internal/transfers", dependencies=[Depends(internal_only)])
def internal_transfer(data: TransferIn, s: Session = Depends(db)):
    if data.from_account_id == data.to_account_id:
        raise HTTPException(400, "Source and destination accounts must be different")
    if (prior := _replay(s, data.request_id)):
        return prior
    # lock both rows in a fixed order to avoid deadlocks
    rows = s.execute(select(Account).where(Account.id.in_([data.from_account_id, data.to_account_id]))
                     .order_by(Account.id).with_for_update()).scalars().all()
    by_id = {a.id: a for a in rows}
    src, dst = by_id.get(data.from_account_id), by_id.get(data.to_account_id)
    if not src:
        raise HTTPException(404, "Source account not found")
    if not dst:
        raise HTTPException(404, "Destination account not found")
    if src.owner_user_id != data.user_id:
        raise HTTPException(403, "You do not have access to the source account")
    if src.currency != dst.currency:
        raise HTTPException(400, "Cross-currency transfers are not supported")
    if src.balance < data.amount:
        raise HTTPException(409, f"Insufficient funds: available balance is {src.balance}, requested {data.amount}")
    src.balance = src.balance - data.amount
    dst.balance = dst.balance + data.amount
    result = {"request_id": data.request_id, "kind": "TRANSFER", "from_account_id": src.id, "to_account_id": dst.id,
              "to_owner_user_id": dst.owner_user_id, "amount": str(data.amount),
              "source_balance_after": str(src.balance), "destination_balance_after": str(dst.balance)}
    s.add(Posting(request_id=data.request_id, kind="TRANSFER", result=json.dumps(result)))
    try:
        s.commit()  # single commit => debit and credit are atomic
    except IntegrityError:
        s.rollback()
        return _replay(s, data.request_id)
    log_event("transfer applied", request_id=data.request_id, from_account_id=src.id, to_account_id=dst.id)
    return result
