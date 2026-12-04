"""customer-service: customer profile and KYC status.
Own data store: PostgreSQL database customer_db (table customers)."""
import os
from datetime import datetime

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import DateTime, Integer, String, create_engine, func, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from common import admin, health_payload, install, internal_only, log_event, principal

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./customer.db")
engine = create_engine(DATABASE_URL, pool_pre_ping=True,
                       connect_args={"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {})


class Base(DeclarativeBase):
    pass


class Customer(Base):
    __tablename__ = "customers"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(255))
    phone: Mapped[str | None] = mapped_column(String(30), nullable=True)
    address: Mapped[str | None] = mapped_column(String(500), nullable=True)
    kyc_status: Mapped[str] = mapped_column(String(20), default="PENDING")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


Base.metadata.create_all(engine)
app = FastAPI(title="Customer Service")
install(app)


def db():
    with Session(engine) as s:
        yield s


class ProfileIn(BaseModel):
    full_name: str = Field(min_length=2, max_length=255)
    phone: str | None = Field(default=None, max_length=30)
    address: str | None = Field(default=None, max_length=500)


class KycIn(BaseModel):
    status: str = Field(pattern="^(PENDING|VERIFIED|REJECTED)$")


def out(c: Customer):
    return {"id": c.id, "user_id": c.user_id, "full_name": c.full_name, "phone": c.phone,
            "address": c.address, "kyc_status": c.kyc_status, "created_at": c.created_at}


@app.get("/health")
def health():
    return health_payload()


@app.post("/customers", status_code=201)
def create_profile(data: ProfileIn, p: dict = Depends(principal), s: Session = Depends(db)):
    if s.scalar(select(Customer).where(Customer.user_id == p["user_id"])):
        raise HTTPException(409, "Profile already exists; use PUT /customers/me to update it")
    c = Customer(user_id=p["user_id"], full_name=data.full_name, phone=data.phone, address=data.address)
    s.add(c)
    s.commit()
    s.refresh(c)
    log_event("customer profile created", user_id=p["user_id"])
    return out(c)


@app.get("/customers/me")
def my_profile(p: dict = Depends(principal), s: Session = Depends(db)):
    c = s.scalar(select(Customer).where(Customer.user_id == p["user_id"]))
    if not c:
        raise HTTPException(404, "No profile yet; create one with POST /customers")
    return out(c)


@app.put("/customers/me")
def update_profile(data: ProfileIn, p: dict = Depends(principal), s: Session = Depends(db)):
    c = s.scalar(select(Customer).where(Customer.user_id == p["user_id"]))
    if not c:
        raise HTTPException(404, "No profile yet; create one with POST /customers")
    c.full_name, c.phone, c.address = data.full_name, data.phone, data.address
    s.commit()
    s.refresh(c)
    return out(c)


@app.get("/customers/{user_id}")
def get_customer(user_id: int, p: dict = Depends(principal), s: Session = Depends(db)):
    if p.get("role") != "ADMIN" and p["user_id"] != user_id:
        raise HTTPException(403, "You can only view your own profile")
    c = s.scalar(select(Customer).where(Customer.user_id == user_id))
    if not c:
        raise HTTPException(404, "Customer not found")
    return out(c)


@app.put("/customers/{user_id}/kyc")
def set_kyc(user_id: int, data: KycIn, _: dict = Depends(admin), s: Session = Depends(db)):
    c = s.scalar(select(Customer).where(Customer.user_id == user_id))
    if not c:
        raise HTTPException(404, "Customer not found")
    c.kyc_status = data.status
    s.commit()
    log_event("kyc status changed", user_id=user_id, kyc_status=data.status)
    return out(c)


# ---- internal (service-to-service only; blocked at the gateway) ----
@app.get("/internal/customers/{user_id}", dependencies=[Depends(internal_only)])
def internal_customer(user_id: int, s: Session = Depends(db)):
    c = s.scalar(select(Customer).where(Customer.user_id == user_id))
    if not c:
        raise HTTPException(404, "Customer profile not found")
    return {"user_id": c.user_id, "kyc_status": c.kyc_status}
