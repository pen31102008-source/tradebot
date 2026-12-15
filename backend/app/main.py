import asyncio
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import select
from sqlalchemy.orm import Session

from .auth import auth_store, ensure_auth_secret, get_current_user, issue_token_response, verify_password
from .config import settings
from .db import SessionLocal, get_db
from .db_models import Portfolio, TradeEvent, UserSettings
from .market import discover_solana_pairs
from .portfolio_engine import dashboard_for_user, process_paper_tick
from .schemas import Credentials

market_cache = []
market_error = None


async def scanner():
    global market_cache, market_error
    while True:
        try:
            market_cache = await discover_solana_pairs()
            market_error = None
            with SessionLocal() as db:
                process_paper_tick(db, market_cache)
        except Exception as exc:
            market_error = str(exc)[:200]
        await asyncio.sleep(settings.scan_interval_seconds)


@asynccontextmanager
async def lifespan(app):
    task = asyncio.create_task(scanner())
    yield
    task.cancel()


app = FastAPI(title="Solana Memecoin Trader", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_methods=["GET", "POST", "OPTIONS"], allow_headers=["Authorization", "Content-Type"])


@app.get("/health")
def health():
    return {"ok": True, "mode": "PAPER", "live_trading_enabled": False}


@app.post("/auth/register", status_code=status.HTTP_201_CREATED)
def register(credentials: Credentials):
    ensure_auth_secret()
    user = auth_store.create_user(credentials.email, credentials.password)
    if user is None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="An account with this email already exists")
    return issue_token_response(user)


@app.post("/auth/login")
def login(credentials: Credentials):
    ensure_auth_secret()
    user_record = auth_store.get_user_by_email(credentials.email)
    if user_record is None or not verify_password(credentials.password, user_record["password_hash"]):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password", headers={"WWW-Authenticate": "Bearer"})
    user = {key: user_record[key] for key in ("id", "email", "created_at")}
    return issue_token_response(user)


@app.get("/auth/me")
def me(user: dict = Depends(get_current_user)):
    return user


@app.get("/dashboard")
def dashboard(user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    return dashboard_for_user(db, user["id"])


@app.get("/market")
def market():
    return {"pairs": [p.model_dump() for p in market_cache], "error": market_error}


@app.post("/bot/start")
def start(user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    portfolio = db.scalar(select(Portfolio).where(Portfolio.user_id == user["id"]))
    if portfolio is None:
        raise HTTPException(status_code=404, detail="Portfolio not found")
    portfolio.is_running = True
    db.add(TradeEvent(portfolio_id=portfolio.id, kind="success", message="Paper bot started"))
    db.commit()
    return {"ok": True, "bot_running": True, "mode": "PAPER"}


@app.post("/bot/stop")
def stop(user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    portfolio = db.scalar(select(Portfolio).where(Portfolio.user_id == user["id"]))
    if portfolio is None:
        raise HTTPException(status_code=404, detail="Portfolio not found")
    portfolio.is_running = False
    db.add(TradeEvent(portfolio_id=portfolio.id, kind="warning", message="Paper bot stopped"))
    db.commit()
    return {"ok": True, "bot_running": False, "mode": "PAPER"}


@app.get("/settings")
def get_settings(user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    prefs = db.scalar(select(UserSettings).where(UserSettings.user_id == user["id"]))
    return {
        "network": "Solana", "mode": "PAPER", "starting_balance_usd": settings.starting_balance_usd,
        "max_position_pct": float(prefs.max_position_pct) if prefs else settings.max_position_pct,
        "max_open_positions": prefs.max_open_positions if prefs else settings.max_open_positions,
        "daily_loss_limit_pct": float(prefs.daily_loss_limit_pct) if prefs else settings.daily_loss_limit_pct,
        "stop_loss_pct": float(prefs.stop_loss_pct) if prefs else settings.stop_loss_pct,
        "take_profit_pct": float(prefs.take_profit_pct) if prefs else settings.take_profit_pct,
        "auto_paper_enabled": prefs.auto_paper_enabled if prefs else settings.auto_paper_enabled,
        "live_trading_enabled": False,
    }
