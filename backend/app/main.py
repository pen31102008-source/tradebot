import asyncio
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone
from contextlib import asynccontextmanager

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .auth import auth_store, ensure_auth_secret, get_current_user, issue_token_response, verify_password
from .config import settings
from .db import SessionLocal, get_db
from .db_models import Portfolio, Position, TradeEvent, UserSettings, TelegramLink, NotificationPreferences, UserRecord
from .market import discover_solana_pairs
from .portfolio_engine import dashboard_for_user, process_paper_tick
from .schemas import Credentials, TelegramCode, UserSettingsUpdate, NotificationPreferencesUpdate

market_cache = []
market_error = None
seen_tokens = set()


async def telegram_send(chat_id: str, message: str):
    if not settings.telegram_bot_token:
        return
    url = f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage"
    async with httpx.AsyncClient(timeout=10) as client:
        response = await client.post(url, json={"chat_id": chat_id, "text": message})
        response.raise_for_status()


async def deliver_notifications(items: list[tuple[str, str, str]]):
    if not items or not settings.telegram_bot_token:
        return
    with SessionLocal() as db:
        for user_id, kind, message in items:
            link = db.scalar(select(TelegramLink).where(TelegramLink.user_id == user_id))
            prefs = db.scalar(select(NotificationPreferences).where(NotificationPreferences.user_id == user_id))
            if not link or not link.telegram_user_id or not prefs or not getattr(prefs, kind, False):
                continue
            try:
                await telegram_send(link.telegram_user_id, message)
            except Exception:
                continue


async def scanner():
    global market_cache, market_error, seen_tokens
    while True:
        try:
            market_cache = await discover_solana_pairs()
            market_error = None
            current = {p.address for p in market_cache}
            new_pairs = [p for p in market_cache if p.address not in seen_tokens and p.score >= 80]
            notifications = []
            if seen_tokens and new_pairs:
                with SessionLocal() as db:
                    linked = db.execute(select(TelegramLink.user_id, TelegramLink.telegram_user_id).where(TelegramLink.telegram_user_id.is_not(None))).all()
                    for user_id, chat_id in linked:
                        pref = db.scalar(select(NotificationPreferences).where(NotificationPreferences.user_id == user_id))
                        if pref and pref.new_tokens:
                            for pair in new_pairs[:5]:
                                notifications.append((user_id, "new_tokens", f"New Solana token: {pair.symbol} — screening score {pair.score}/100"))
            seen_tokens.update(current)
            with SessionLocal() as db:
                notifications.extend(process_paper_tick(db, market_cache))
            await deliver_notifications(notifications)
        except Exception as exc:
            market_error = str(exc)[:200]
        await asyncio.sleep(settings.scan_interval_seconds)


async def register_telegram_webhook():
    if not settings.telegram_bot_token or len(settings.telegram_webhook_secret) < 32:
        return
    webhook_url = "https://tradebot-api-production-d93658ed.up.railway.app/telegram/webhook"
    api_url = f"https://api.telegram.org/bot{settings.telegram_bot_token}/setWebhook"
    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.post(api_url, json={
            "url": webhook_url,
            "secret_token": settings.telegram_webhook_secret,
            "allowed_updates": ["message"],
        })
        response.raise_for_status()
        result = response.json()
        if not result.get("ok"):
            raise RuntimeError("Telegram webhook registration was rejected")


@asynccontextmanager
async def lifespan(app):
    try:
        await register_telegram_webhook()
    except Exception:
        # Keep the PAPER API available; webhook registration can be retried on restart.
        pass
    task = asyncio.create_task(scanner())
    yield
    task.cancel()


app = FastAPI(title="Solana Memecoin Trader", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_methods=["GET", "POST", "OPTIONS"], allow_headers=["Authorization", "Content-Type", "X-Telegram-Bot-Api-Secret-Token"])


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


@app.post("/auth/telegram/exchange")
def telegram_exchange(payload: TelegramCode, db: Session = Depends(get_db)):
    if not settings.telegram_bot_token:
        raise HTTPException(status_code=503, detail="Telegram bot is not configured")
    code_hash = hashlib.sha256(payload.code.encode()).hexdigest()
    # Consume the login code in one conditional UPDATE so concurrent exchanges
    # cannot both redeem the same one-time code.
    user_id = db.execute(
        update(TelegramLink)
        .where(
            TelegramLink.login_code_hash == code_hash,
            TelegramLink.login_code_expires_at > datetime.now(timezone.utc),
        )
        .values(login_code_hash=None, login_code_expires_at=None)
        .returning(TelegramLink.user_id)
    ).scalar_one_or_none()
    db.commit()
    if user_id is None:
        raise HTTPException(status_code=401, detail="Invalid or expired Telegram login code")
    user = db.get(UserRecord, user_id)
    if user is None:
        raise HTTPException(status_code=401, detail="Account not found")
    return issue_token_response({"id": user.id, "email": user.email, "created_at": user.created_at.isoformat()})


@app.get("/auth/me")
def me(user: dict = Depends(get_current_user)):
    return user


@app.post("/telegram/link-code")
def telegram_link_code(user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    if not settings.telegram_bot_username:
        raise HTTPException(status_code=503, detail="Telegram bot username is not configured")
    link = db.scalar(select(TelegramLink).where(TelegramLink.user_id == user["id"]))
    if link is None:
        link = TelegramLink(user_id=user["id"])
        db.add(link)
    code = secrets.token_urlsafe(32)
    link.linking_code_hash = hashlib.sha256(code.encode()).hexdigest()
    link.linking_code_expires_at = datetime.now(timezone.utc) + timedelta(minutes=10)
    db.commit()
    return {"code": code, "expires_in": 600, "bot_url": f"https://t.me/{settings.telegram_bot_username}?start={code}"}


@app.post("/telegram/webhook")
async def telegram_webhook(update: dict, x_telegram_bot_api_secret_token: str | None = Header(default=None)):
    expected = settings.telegram_webhook_secret
    if len(expected) < 32 or not hmac.compare_digest(x_telegram_bot_api_secret_token or "", expected):
        raise HTTPException(status_code=403, detail="Invalid webhook secret")
    if not settings.telegram_bot_token:
        raise HTTPException(status_code=503, detail="Telegram bot token is not configured")
    message = update.get("message") or {}
    text = (message.get("text") or "").strip()
    sender = message.get("from") or {}
    chat = message.get("chat") or {}
    telegram_id = str(sender.get("id") or "")
    chat_id = str(chat.get("id") or "")
    if not telegram_id or not chat_id:
        return {"ok": True}
    if text.startswith("/start "):
        raw_code = text.split(maxsplit=1)[1].strip()
        digest = hashlib.sha256(raw_code.encode()).hexdigest()
        with SessionLocal.begin() as db:
            link = db.scalar(select(TelegramLink).where(TelegramLink.linking_code_hash == digest))
            if link and link.linking_code_expires_at:
                expires = link.linking_code_expires_at
                if expires.tzinfo is None:
                    expires = expires.replace(tzinfo=timezone.utc)
                if expires > datetime.now(timezone.utc):
                    link.telegram_user_id = telegram_id
                    link.linked_at = datetime.now(timezone.utc)
                    link.linking_code_hash = None
                    link.linking_code_expires_at = None
                    reply = "Telegram успешно привязан. Теперь сюда будут приходить уведомления и коды входа."
                else:
                    reply = "Срок действия кода истёк. Создайте новый код в приложении."
            else:
                reply = "Код привязки недействителен. Создайте новый код в приложении."
        await telegram_send(chat_id, reply)
    elif text in {"/help", "/commands"}:
        await telegram_send(chat_id, "Команды PAPER:\n/status — состояние и PnL\n/balance — баланс\n/positions — открытые позиции\n/market — найденные токены\n/bot_on — запустить\n/bot_off — остановить\n/login — код входа\nРеальные сделки отключены.")
    elif text in {"/status", "/balance", "/positions", "/market", "/bot_on", "/bot_off"}:
        with SessionLocal.begin() as db:
            link = db.scalar(select(TelegramLink).where(TelegramLink.telegram_user_id == telegram_id))
            portfolio = db.scalar(select(Portfolio).where(Portfolio.user_id == link.user_id)) if link else None
            if portfolio is None:
                reply = "Сначала привяжите Telegram в приложении."
            elif text == "/bot_on":
                portfolio.is_running = True
                db.add(TradeEvent(portfolio_id=portfolio.id, kind="success", message="Paper bot started from Telegram"))
                reply = "Paper Trading запущен. Только виртуальные средства."
            elif text == "/bot_off":
                portfolio.is_running = False
                db.add(TradeEvent(portfolio_id=portfolio.id, kind="warning", message="Paper bot stopped from Telegram"))
                reply = "Paper Trading остановлен."
            else:
                positions = db.scalars(select(Position).where(Position.portfolio_id == portfolio.id, Position.status == "OPEN")).all()
                cash = float(portfolio.cash_balance_usd)
                equity = cash + sum(float(p.current_price_usd) * float(p.quantity) for p in positions)
                pnl = equity - float(portfolio.starting_balance_usd)
                if text in {"/status", "/balance"}:
                    reply = f"Режим: PAPER\nБот: {'работает' if portfolio.is_running else 'остановлен'}\nДеньги: ${cash:.2f}\nКапитал: ${equity:.2f}\nPnL: {pnl:+.2f} USD\nПозиции: {len(positions)}\nРеальная торговля: ВЫКЛЮЧЕНА"
                elif text == "/positions":
                    reply = "Открытых виртуальных позиций нет." if not positions else "Открытые PAPER-позиции:\n" + "\n".join(f"{p.symbol}: ${float(p.invested_usd):.2f}" for p in positions[:10])
                else:
                    top = sorted(market_cache, key=lambda pair: pair.score, reverse=True)[:5]
                    reply = "Сканер пока не нашёл токены." if not top else "Топ токенов:\n" + "\n".join(f"{p.symbol}: score {p.score}/100, liquidity ${p.liquidity_usd:,.0f}" for p in top)
        await telegram_send(chat_id, reply)
    elif text == "/login":
        code = secrets.token_urlsafe(32)
        with SessionLocal.begin() as db:
            link = db.scalar(select(TelegramLink).where(TelegramLink.telegram_user_id == telegram_id))
            if link is None:
                reply = "Сначала привяжите Telegram в приложении."
            else:
                link.login_code_hash = hashlib.sha256(code.encode()).hexdigest()
                link.login_code_expires_at = datetime.now(timezone.utc) + timedelta(minutes=5)
                reply = f"Код входа: {code}\nДействует 5 минут. Введите его в приложении."
        await telegram_send(chat_id, reply)
    elif text == "/start":
        await telegram_send(chat_id, "Привет! Откройте приложение и создайте код привязки Telegram.")
    return {"ok": True}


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
async def stop(user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    portfolio = db.scalar(select(Portfolio).where(Portfolio.user_id == user["id"]))
    if portfolio is None:
        raise HTTPException(status_code=404, detail="Portfolio not found")
    portfolio.is_running = False
    db.add(TradeEvent(portfolio_id=portfolio.id, kind="warning", message="Paper bot stopped"))
    db.commit()
    await deliver_notifications([(user["id"], "errors_and_stops", "Paper bot stopped manually")])
    return {"ok": True, "bot_running": False, "mode": "PAPER"}



@app.put("/settings")
def update_settings(payload: UserSettingsUpdate, user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    prefs = db.scalar(select(UserSettings).where(UserSettings.user_id == user["id"]))
    if prefs is None:
        raise HTTPException(status_code=404, detail="User settings not found")
    for field in payload.model_fields:
        setattr(prefs, field, getattr(payload, field))
    db.commit()
    return get_settings(user, db)


@app.get("/notifications")
def get_notifications(user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    prefs = db.scalar(select(NotificationPreferences).where(NotificationPreferences.user_id == user["id"]))
    if prefs is None:
        raise HTTPException(status_code=404, detail="Notification preferences not found")
    return {
        "new_tokens": prefs.new_tokens,
        "trade_opened": prefs.trade_opened,
        "trade_closed": prefs.trade_closed,
        "stop_loss_take_profit": prefs.stop_loss_take_profit,
        "errors_and_stops": prefs.errors_and_stops,
    }


@app.put("/notifications")
def update_notifications(payload: NotificationPreferencesUpdate, user: dict = Depends(get_current_user), db: Session = Depends(get_db)):
    prefs = db.scalar(select(NotificationPreferences).where(NotificationPreferences.user_id == user["id"]))
    if prefs is None:
        raise HTTPException(status_code=404, detail="Notification preferences not found")
    for field in payload.model_fields_set:
        value = getattr(payload, field)
        if value is not None:
            setattr(prefs, field, value)
    db.commit()
    return get_notifications(user, db)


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
