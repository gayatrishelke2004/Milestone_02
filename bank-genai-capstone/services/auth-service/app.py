"""auth-service: registration, login, JWT issue and validation, roles.
Own data store: PostgreSQL database auth_db (table users).
Customers self-register; ADMIN users are seeded from environment variables so
nobody can make themselves an admin through the public API."""
import os
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt
from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import DateTime, Integer, String, create_engine, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from common import JWT_SECRET, health_payload, install, log_event, principal
from events import publish

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./auth.db")
TOKEN_HOURS = int(os.getenv("JWT_TTL_HOURS", "8"))
engine = create_engine(DATABASE_URL, pool_pre_ping=True,
                       connect_args={"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {})


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(20), default="CUSTOMER")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


Base.metadata.create_all(engine)
app = FastAPI(title="Auth Service")
install(app)


def db():
    with Session(engine) as s:
        yield s


def _hash(pw: str) -> str:
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt()).decode()


def seed_admin():
    email, pw = os.getenv("ADMIN_EMAIL"), os.getenv("ADMIN_PASSWORD")
    if not email or not pw:
        return
    with Session(engine) as s:
        if not s.scalar(select(User).where(User.email == email.lower())):
            s.add(User(email=email.lower(), password_hash=_hash(pw), role="ADMIN"))
            try:
                s.commit()
                log_event("admin user seeded", email=email.lower())
            except IntegrityError:
                s.rollback()


seed_admin()


class Register(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)


class Login(BaseModel):
    email: str = Field(min_length=3, max_length=255)  # not EmailStr: seeded admin may use a .local address
    password: str = Field(min_length=1, max_length=128)


@app.get("/health")
def health():
    return health_payload()


@app.post("/register", status_code=201)
def register(data: Register, s: Session = Depends(db)):
    if s.scalar(select(User).where(User.email == data.email.lower())):
        raise HTTPException(409, "Email already registered")
    user = User(email=data.email.lower(), password_hash=_hash(data.password), role="CUSTOMER")
    s.add(user)
    try:
        s.commit()
    except IntegrityError:
        s.rollback()
        raise HTTPException(409, "Email already registered")
    s.refresh(user)
    log_event("user registered", user_id=user.id)
    return {"id": user.id, "email": user.email, "role": user.role}


@app.post("/login")
def login(data: Login, s: Session = Depends(db)):
    user = s.scalar(select(User).where(User.email == data.email.lower()))
    if not user or not bcrypt.checkpw(data.password.encode(), user.password_hash.encode()):
        raise HTTPException(401, "Invalid email or password")
    now = datetime.now(timezone.utc)
    token = jwt.encode({"sub": str(user.id), "email": user.email, "role": user.role,
                        "iat": now, "exp": now + timedelta(hours=TOKEN_HOURS)}, JWT_SECRET, algorithm="HS256")
    publish({"event_type": "user.login", "user_id": user.id, "occurred_at": now.isoformat()})
    return {"access_token": token, "token_type": "bearer", "expires_in": TOKEN_HOURS * 3600,
            "user_id": user.id, "role": user.role}


@app.post("/validate")
def validate(p: dict = Depends(principal)):
    return {"valid": True, "user_id": p["user_id"], "email": p.get("email"), "role": p.get("role")}


@app.get("/me")
def me(p: dict = Depends(principal)):
    return {"user_id": p["user_id"], "email": p.get("email"), "role": p.get("role")}
