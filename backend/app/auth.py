import re
from pathlib import Path
from datetime import datetime, timedelta, timezone

import jwt
from sqlalchemy import create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pwdlib import PasswordHash

from .config import settings, normalize_database_url
from .db import Base
from .db_models import UserRecord, Portfolio, UserSettings, TelegramLink, NotificationPreferences

_password_hash = PasswordHash.recommended()
_bearer = HTTPBearer(auto_error=False)
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class AuthStore:
    """SQLAlchemy-backed identity store; supports SQLite locally and PostgreSQL in production."""

    def __init__(self, database_url: str):
        if "://" not in database_url:
            database_url = f"sqlite:///{Path(database_url).resolve().as_posix()}"
        database_url = normalize_database_url(database_url)
        database_url = normalize_database_url(database_url)
        options = {"connect_args": {"check_same_thread": False}} if database_url.startswith("sqlite") else {"pool_pre_ping": True}
        self.engine = create_engine(database_url, **options)
        self.sessions = sessionmaker(bind=self.engine, autoflush=False, expire_on_commit=False)
        Base.metadata.create_all(self.engine)

    def create_user(self, email: str, password: str):
        user = UserRecord(email=email, password_hash=_password_hash.hash(password))
        try:
            with self.sessions.begin() as session:
                session.add(user)
                session.flush()
                session.add(Portfolio(user_id=user.id, starting_balance_usd=settings.starting_balance_usd, cash_balance_usd=settings.starting_balance_usd, daily_start_equity_usd=settings.starting_balance_usd))
                session.add(UserSettings(user_id=user.id))
                session.add(TelegramLink(user_id=user.id))
                session.add(NotificationPreferences(user_id=user.id))
                result = {"id": user.id, "email": user.email, "created_at": user.created_at.isoformat()}
        except IntegrityError:
            return None
        return result

    def get_user_by_email(self, email: str):
        with self.sessions() as session:
            user = session.scalar(select(UserRecord).where(UserRecord.email == email))
            if user is None:
                return None
            return {"id": user.id, "email": user.email, "password_hash": user.password_hash, "created_at": user.created_at.isoformat()}

    def get_user_by_id(self, user_id: str):
        with self.sessions() as session:
            user = session.get(UserRecord, user_id)
            if user is None:
                return None
            return {"id": user.id, "email": user.email, "created_at": user.created_at.isoformat()}


auth_store = AuthStore(settings.database_url)


def validate_email(email: str) -> str:
    normalized = email.strip().lower()
    if len(normalized) > 254 or not _EMAIL_RE.fullmatch(normalized):
        raise ValueError("Enter a valid email address")
    return normalized


def verify_password(password: str, password_digest: str) -> bool:
    return _password_hash.verify(password, password_digest)


def ensure_auth_secret():
    secret = settings.auth_secret_key
    if len(secret) < 32 or secret.lower().startswith("replace-with"):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication is not configured: set AUTH_SECRET_KEY to a unique random value of at least 32 characters.",
        )


def create_access_token(user: dict) -> tuple[str, int]:
    ensure_auth_secret()
    expires_in = settings.auth_token_expire_minutes * 60
    now = datetime.now(timezone.utc)
    payload = {"sub": user["id"], "email": user["email"], "iat": now, "exp": now + timedelta(seconds=expires_in)}
    token = jwt.encode(payload, settings.auth_secret_key, algorithm="HS256")
    return token, expires_in


def issue_token_response(user: dict):
    token, expires_in = create_access_token(user)
    return {"access_token": token, "token_type": "bearer", "expires_in": expires_in, "user": user}


def get_current_user(credentials: HTTPAuthorizationCredentials | None = Depends(_bearer)):
    unauthorized = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise unauthorized
    ensure_auth_secret()
    try:
        payload = jwt.decode(credentials.credentials, settings.auth_secret_key, algorithms=["HS256"], options={"require": ["sub", "exp"]})
        user = auth_store.get_user_by_id(payload["sub"])
    except (jwt.InvalidTokenError, KeyError, TypeError):
        raise unauthorized
    if user is None:
        raise unauthorized
    return user
