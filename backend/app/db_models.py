"""Persistent, tenant-isolated database schema."""
import uuid
from datetime import datetime, timezone
from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship
from .db import Base

def new_id() -> str:
    return str(uuid.uuid4())

def utc_now() -> datetime:
    return datetime.now(timezone.utc)

class UserRecord(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    email: Mapped[str] = mapped_column(String(254), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(512))
    email_verified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    portfolio: Mapped["Portfolio"] = relationship(back_populates="user", uselist=False)
    settings: Mapped["UserSettings"] = relationship(back_populates="user", uselist=False)

class Portfolio(Base):
    __tablename__ = "portfolios"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True, index=True)
    starting_balance_usd: Mapped[float] = mapped_column(Numeric(18, 8), default=50)
    cash_balance_usd: Mapped[float] = mapped_column(Numeric(18, 8), default=50)
    mode: Mapped[str] = mapped_column(String(16), default="PAPER")
    is_running: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)
    daily_start_equity_usd: Mapped[float] = mapped_column(Numeric(18, 8), default=50)
    risk_day: Mapped[object] = mapped_column(Date, default=lambda: datetime.now(timezone.utc).date())
    user: Mapped[UserRecord] = relationship(back_populates="portfolio")
    positions: Mapped[list["Position"]] = relationship(back_populates="portfolio", cascade="all, delete-orphan")
    events: Mapped[list["TradeEvent"]] = relationship(back_populates="portfolio", cascade="all, delete-orphan")

class Position(Base):
    __tablename__ = "positions"
    __table_args__ = (Index("ix_positions_portfolio_status", "portfolio_id", "status"), Index("ix_positions_portfolio_token", "portfolio_id", "token_address", "status"))
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    portfolio_id: Mapped[str] = mapped_column(ForeignKey("portfolios.id", ondelete="CASCADE"), index=True)
    token_address: Mapped[str] = mapped_column(String(64))
    symbol: Mapped[str] = mapped_column(String(32))
    entry_price_usd: Mapped[float] = mapped_column(Numeric(28, 12))
    current_price_usd: Mapped[float] = mapped_column(Numeric(28, 12))
    quantity: Mapped[float] = mapped_column(Numeric(36, 12))
    invested_usd: Mapped[float] = mapped_column(Numeric(18, 8))
    status: Mapped[str] = mapped_column(String(16), default="OPEN")
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    portfolio: Mapped[Portfolio] = relationship(back_populates="positions")

class TradeEvent(Base):
    __tablename__ = "trade_events"
    __table_args__ = (Index("ix_trade_events_portfolio_created", "portfolio_id", "created_at"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    portfolio_id: Mapped[str] = mapped_column(ForeignKey("portfolios.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(24))
    message: Mapped[str] = mapped_column(Text)
    token_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    amount_usd: Mapped[float | None] = mapped_column(Numeric(18, 8), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    portfolio: Mapped[Portfolio] = relationship(back_populates="events")

class UserSettings(Base):
    __tablename__ = "user_settings"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True, index=True)
    max_position_pct: Mapped[float] = mapped_column(Numeric(6, 4), default=0.05)
    max_open_positions: Mapped[int] = mapped_column(Integer, default=3)
    daily_loss_limit_pct: Mapped[float] = mapped_column(Numeric(6, 4), default=0.10)
    stop_loss_pct: Mapped[float] = mapped_column(Numeric(6, 4), default=0.12)
    take_profit_pct: Mapped[float] = mapped_column(Numeric(6, 4), default=0.25)
    auto_paper_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    user: Mapped[UserRecord] = relationship(back_populates="settings")

class TelegramLink(Base):
    __tablename__ = "telegram_links"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True, index=True)
    telegram_user_id: Mapped[str | None] = mapped_column(String(32), unique=True, nullable=True)
    linking_code_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    linking_code_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    linked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    login_code_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    login_code_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

class NotificationPreferences(Base):
    __tablename__ = "notification_preferences"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True, index=True)
    new_tokens: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    trade_opened: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    trade_closed: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    stop_loss_take_profit: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    errors_and_stops: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
