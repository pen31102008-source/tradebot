import asyncio
import hashlib
import hmac
import json
import logging
import secrets
import sys
import time
from datetime import datetime, timedelta, timezone
from contextlib import asynccontextmanager

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, status
from fastapi.responses import HTMLResponse
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .auth import auth_store, ensure_auth_secret, get_current_user, issue_token_response, verify_password
from .config import settings
from .db import SessionLocal, get_db
from .db_models import Portfolio, Position, TradeEvent, UserSettings, TelegramLink, NotificationPreferences, UserRecord
from .market import discover_solana_pairs, paper_eligibility_reasons
from .portfolio_engine import dashboard_for_user, process_paper_tick
from .schemas import Credentials, TelegramCode, UserSettingsUpdate, NotificationPreferencesUpdate

logger = logging.getLogger("tradebot")
if not logger.handlers:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    logger.addHandler(handler)
logger.setLevel(logging.INFO)
logger.propagate = False

market_cache = []
market_error = None
seen_tokens = set()
scanner_stats = {
    "scanner_running": False,
    "last_scan_at": None,
    "last_scan_duration_ms": None,
    "cycles_completed": 0,
    "tokens_seen": 0,
    "rugcheck_checked": 0,
    "rugcheck_requested": 0,
    "rugcheck_failed": 0,
    "eligible_candidates": 0,
    "open_positions_missing_market_data": 0,
    "top_candidate_rejections": [],
    "rejected_by_reason": {},
    "new_high_score_tokens": 0,
    "paper_buys_last_scan": 0,
    "paper_sells_last_scan": 0,
    "last_error": None,
}


TELEGRAM_QUICK_KEYBOARD = {
    "keyboard": [
        [{"text": "/status"}, {"text": "/balance"}],
        [{"text": "/positions"}, {"text": "/market"}],
        [{"text": "/bot_on"}, {"text": "/bot_off"}],
        [{"text": "/login"}, {"text": "/help"}],
    ],
    "resize_keyboard": True,
    "is_persistent": True,
    "input_field_placeholder": "Выберите команду…",
}


async def telegram_send(chat_id: str, message: str):
    if not settings.telegram_bot_token:
        return
    url = f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage"
    async with httpx.AsyncClient(timeout=10) as client:
        response = await client.post(url, json={
            "chat_id": chat_id,
            "text": message,
            "reply_markup": TELEGRAM_QUICK_KEYBOARD,
        })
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
                logger.warning("Telegram notification delivery failed for a linked account")


async def scanner():
    global market_cache, market_error, seen_tokens
    scanner_stats["scanner_running"] = True
    while True:
        started = time.monotonic()
        try:
            with SessionLocal() as db:
                open_position_addresses = db.scalars(
                    select(Position.token_address)
                    .where(Position.status == "OPEN")
                    .distinct()
                    .limit(100)
                ).all()
            market_cache = await discover_solana_pairs(extra_addresses=open_position_addresses)
            market_error = None
            current = {p.address for p in market_cache}
            missing_open_positions = sum(address not in current for address in open_position_addresses)
            rejected_by_reason = {}
            eligible = []
            for pair in market_cache:
                reasons = paper_eligibility_reasons(pair)
                if reasons:
                    for reason in reasons:
                        rejected_by_reason[reason] = rejected_by_reason.get(reason, 0) + 1
                else:
                    eligible.append(pair)
            eligible_addresses = {pair.address for pair in eligible}
            new_pairs = [
                pair for pair in market_cache
                if pair.address not in seen_tokens
                and pair.address in eligible_addresses
                and pair.address not in open_position_addresses
                and pair.score >= 80
            ]
            rugcheck_checked = sum(
                not any(flag in {"RugCheck not checked", "RugCheck data unavailable"} for flag in pair.risk_flags)
                for pair in market_cache
            )
            rugcheck_requested = min(len(market_cache), 12) if settings.rugcheck_enabled else 0
            top_candidate_rejections = []
            for pair in sorted(market_cache, key=lambda item: item.liquidity_usd, reverse=True)[:12]:
                reasons = paper_eligibility_reasons(pair)
                if reasons:
                    top_candidate_rejections.append({
                        "symbol": pair.symbol,
                        "address": pair.address,
                        "score": pair.score,
                        "liquidity_usd": pair.liquidity_usd,
                        "volume_24h_usd": pair.volume_24h_usd,
                        "rugcheck_score": pair.rugcheck_score,
                        "top10_holder_pct": pair.top10_holder_pct,
                        "lp_locked_pct": pair.lp_locked_pct,
                        "mint_authority_active": pair.mint_authority_active,
                        "freeze_authority_active": pair.freeze_authority_active,
                        "risk_flags": pair.risk_flags[:5],
                        "reasons": reasons,
                    })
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
            scanner_stats.update({
                "last_scan_at": datetime.now(timezone.utc).isoformat(),
                "last_scan_duration_ms": round((time.monotonic() - started) * 1000),
                "cycles_completed": scanner_stats["cycles_completed"] + 1,
                "tokens_seen": len(market_cache),
                "rugcheck_checked": rugcheck_checked,
                "rugcheck_requested": rugcheck_requested,
                "rugcheck_failed": max(0, rugcheck_requested - rugcheck_checked),
                "eligible_candidates": len(eligible),
                "open_positions_missing_market_data": missing_open_positions,
                "rejected_by_reason": rejected_by_reason,
                "top_candidate_rejections": top_candidate_rejections,
                "new_high_score_tokens": len(new_pairs),
                "paper_buys_last_scan": sum(1 for _, kind, message in notifications if kind == "trade_opened" and message.startswith("Paper buy")),
                "paper_sells_last_scan": sum(1 for _, kind, message in notifications if kind == "trade_closed"),
                "last_error": None,
            })
            logger.info(
                "SCANNER_CYCLE %s",
                json.dumps({
                    "tokens_seen": scanner_stats["tokens_seen"],
                    "rugcheck_checked": scanner_stats["rugcheck_checked"],
                    "rugcheck_requested": scanner_stats["rugcheck_requested"],
                    "rugcheck_failed": scanner_stats["rugcheck_failed"],
                    "eligible_candidates": scanner_stats["eligible_candidates"],
                    "open_positions_missing_market_data": scanner_stats["open_positions_missing_market_data"],
                    "rejected_by_reason": scanner_stats["rejected_by_reason"],
                    "top_candidate_rejections": scanner_stats["top_candidate_rejections"],
                    "paper_buys": scanner_stats["paper_buys_last_scan"],
                    "paper_sells": scanner_stats["paper_sells_last_scan"],
                    "duration_ms": scanner_stats["last_scan_duration_ms"],
                }, ensure_ascii=False, sort_keys=True),
            )
            await deliver_notifications(notifications)
        except Exception as exc:
            market_error = str(exc)[:200]
            scanner_stats["last_error"] = market_error
            scanner_stats["last_scan_duration_ms"] = round((time.monotonic() - started) * 1000)
            logger.exception("SCANNER_CYCLE_FAILED error=%s", market_error)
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
        commands_response = await client.post(
            f"https://api.telegram.org/bot{settings.telegram_bot_token}/setMyCommands",
            json={"commands": [
                {"command": "status", "description": "Состояние бота и PnL"},
                {"command": "balance", "description": "Баланс и капитал"},
                {"command": "positions", "description": "Открытые позиции"},
                {"command": "market", "description": "Топ проверенных токенов"},
                {"command": "bot_on", "description": "Запустить Paper Trading"},
                {"command": "bot_off", "description": "Остановить Paper Trading"},
                {"command": "login", "description": "Получить код входа"},
                {"command": "help", "description": "Список команд"},
            ]},
        )
        commands_response.raise_for_status()
        commands_result = commands_response.json()
        if not commands_result.get("ok"):
            raise RuntimeError("Telegram command menu registration was rejected")


@asynccontextmanager
async def lifespan(app):
    try:
        await register_telegram_webhook()
    except Exception:
        # Do not log request details because Telegram API URLs contain the bot token.
        logger.warning("Telegram webhook registration failed; verify Telegram environment configuration")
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
                    top = sorted((pair for pair in market_cache if not paper_eligibility_reasons(pair)), key=lambda pair: pair.score, reverse=True)[:5]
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


@app.get("/scanner/status")
def scanner_status():
    return {
        **scanner_stats,
        "market_error": market_error,
        "scan_interval_seconds": settings.scan_interval_seconds,
        "mode": "PAPER",
        "live_trading_enabled": False,
    }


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
    for field in UserSettingsUpdate.model_fields:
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



WEB_APP_HTML = r"""<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#090d12"><title>Meme Trader — Paper Trading</title>
<style>
:root{color-scheme:dark;--bg:#090d12;--panel:#131b24;--line:#263342;--muted:#82909e;--text:#f4f7fa;--lime:#b6f36b;--red:#ff7777}
*{box-sizing:border-box}body{margin:0;background:radial-gradient(ellipse at 80% 0%,#1a2a27 0,transparent 38%),var(--bg);color:var(--text);font:15px/1.5 Inter,system-ui,Segoe UI,sans-serif}
main{width:min(980px,100%);margin:auto;padding:28px 18px 60px}.top{display:flex;justify-content:space-between;align-items:center;gap:12px;margin-bottom:22px}
.kicker{color:var(--muted);font-size:11px;font-weight:800;letter-spacing:.14em}.brand{font-size:30px;font-weight:850;letter-spacing:-.04em}
.panel{background:rgba(19,27,36,.94);border:1px solid var(--line);border-radius:18px;padding:20px;margin:14px 0}
h2{font-size:18px;margin:0 0 14px}h3{font-size:15px;margin:0 0 8px;color:var(--muted)}
input{width:100%;padding:14px;margin:7px 0;border-radius:11px;border:1px solid var(--line);background:#0d141c;color:var(--text);font:inherit}
button,.button{border:0;border-radius:11px;padding:13px 17px;background:var(--lime);color:#101710;font-weight:800;cursor:pointer;text-decoration:none;display:inline-flex;align-items:center;justify-content:center}
button:disabled{opacity:.5;cursor:wait}.secondary{background:#263342;color:var(--text)}.danger{background:#49272c;color:#ffd9dc}
.switch{background:transparent;color:var(--lime);padding:10px 0}.muted{color:var(--muted)}.error{color:var(--red);white-space:pre-wrap;margin-top:12px}
.hero{display:grid;grid-template-columns:repeat(3,1fr);gap:12px}.metric{background:#0d141c;border:1px solid var(--line);border-radius:13px;padding:16px}
.value{font-size:28px;font-weight:850;letter-spacing:-.04em}.positive{color:var(--lime)}.actions{display:flex;gap:10px;flex-wrap:wrap}
.item{display:flex;justify-content:space-between;gap:12px;padding:13px 0;border-bottom:1px solid #263342}.item:last-child{border:0}
.symbol{font-weight:800}.small{font-size:12px;color:var(--muted)}.tag{font-size:11px;color:var(--lime);border:1px solid #45613a;border-radius:30px;padding:3px 8px}
.hidden{display:none!important}.foot{font-size:11px;color:#657381;text-align:center;margin-top:25px}
@media(max-width:620px){main{padding:18px 12px}.hero{grid-template-columns:1fr}.brand{font-size:25px}.panel{padding:16px}}
</style></head>
<body><main>
<header class="top"><div><div class="kicker">SOLANA · PAPER TRADING</div><div class="brand">Meme Trader</div></div><span class="tag">LIVE TRADING OFF</span></header>
<section id="auth" class="panel">
<h2 id="authTitle">Вход в аккаунт</h2><p class="muted">Персональный демо-портфель с виртуальным стартовым балансом $50.</p>
<form id="authForm"><input id="email" type="email" autocomplete="email" placeholder="Email" required><input id="password" type="password" autocomplete="current-password" placeholder="Пароль (от 12 символов)" minlength="12" required><button id="authSubmit" type="submit">Войти</button></form>
<button id="modeSwitch" class="switch" type="button">Нет аккаунта? Создать</button>
<div style="height:1px;background:#263342;margin:12px 0"></div>
<h3>Вход через Telegram</h3><input id="tgCode" placeholder="Одноразовый код из Telegram /login" autocomplete="one-time-code"><button id="tgLogin" class="secondary" type="button">Войти через Telegram</button>
<div id="authError" class="error"></div></section>
<section id="dashboard" class="hidden">
<div class="panel"><div class="top"><div><div class="kicker">ВАШ ПОРТФЕЛЬ</div><h2 style="margin:5px 0 0">Paper Trading</h2></div><button id="logout" class="secondary" type="button">Выйти</button></div>
<div class="hero"><div class="metric"><div class="muted">Капитал</div><div id="equity" class="value">$50.00</div></div><div class="metric"><div class="muted">Прибыль / убыток</div><div id="pnl" class="value">$0.00</div></div><div class="metric"><div class="muted">Открытые позиции</div><div id="positionsCount" class="value">0 / 3</div></div></div>
<div class="top" style="margin:18px 0 0"><div><span class="muted">Состояние бота: </span><strong id="botState">остановлен</strong></div><span class="tag">ТОЛЬКО ВИРТУАЛЬНЫЕ СРЕДСТВА</span></div>
<div class="actions"><button id="start" type="button">▶ Запустить</button><button id="stop" class="secondary" type="button">■ Остановить</button><button id="linkTelegram" class="secondary" type="button">Привязать Telegram</button><button id="refresh" class="secondary" type="button">Обновить</button></div><div id="dashError" class="error"></div></div>
<div class="panel"><h2>Мониторинг сканера</h2><div class="hero"><div class="metric"><div class="muted">Токенов найдено</div><div id="scanTokens" class="value">—</div></div><div class="metric"><div class="muted">Проверено RugCheck</div><div id="scanRug" class="value">—</div></div><div class="metric"><div class="muted">Прошли фильтры</div><div id="scanEligible" class="value">—</div></div></div><div class="item"><span class="muted">Последний цикл</span><strong id="scanTime">Ожидание…</strong></div><div class="item"><span class="muted">Длительность</span><strong id="scanDuration">—</strong></div><div class="item"><span class="muted">Paper buy / sell за цикл</span><strong id="scanTrades">0 / 0</strong></div><div class="item"><span class="muted">Позиций без свежей цены</span><strong id="scanMissingPrices">0</strong></div><h3>Причины отклонения токенов</h3><div id="scanRejections"><p class="muted">Ожидание данных…</p></div><h3>Топ отклонённых кандидатов</h3><div id="scanTopRejected"><p class="muted">Ожидание данных…</p></div><h3>Последние Paper-сделки</h3><div id="scanPaperEvents"><p class="muted">Пока сделок нет.</p></div><div id="scanError" class="error"></div></div>
<div class="panel"><h2>Найденные токены Solana</h2><div id="market"><p class="muted">Загрузка рынка…</p></div></div>
<div class="panel"><h2>Открытые позиции</h2><div id="positions"><p class="muted">Нет открытых позиций.</p></div></div>
<div class="panel"><h2>Последние события</h2><div id="events"><p class="muted">Пока нет событий.</p></div></div>
</section>
<p class="foot">Демо-режим. Реальные сделки и переводы отключены. Оценка токенов эвристическая и не гарантирует безопасность или прибыль.</p>
</main>
<script>
const $=id=>document.getElementById(id);let token=sessionStorage.getItem('mt_token');let registerMode=false;let busy=false;
function money(n){return '$'+Number(n||0).toFixed(2)}
function showError(id,msg){$(id).textContent=msg||''}
function setBusy(v){busy=v;document.querySelectorAll('button').forEach(b=>b.disabled=v)}
async function api(path,opts={}){const headers={'Content-Type':'application/json',...(token?{Authorization:'Bearer '+token}:{}),...(opts.headers||{})};const r=await fetch(path,{...opts,headers});let d={};try{d=await r.json()}catch{}if(!r.ok)throw new Error(d.detail||('HTTP '+r.status));return d}
function textNode(tag,cls,text){const e=document.createElement(tag);if(cls)e.className=cls;e.textContent=text??'';return e}
function renderList(id,items,make){const root=$(id);root.replaceChildren();if(!items||!items.length){root.append(textNode('p','muted',id==='market'?'Сканер пока не нашёл токены.':'Пока пусто.'));return}items.forEach(x=>root.append(make(x)))}
async function load(){if(!token)return;showError('dashError','');try{const [d,m,scan]=await Promise.all([api('/dashboard'),api('/market'),api('/scanner/status')]);$('scanTokens').textContent=scan.tokens_seen??0;$('scanRug').textContent=(scan.rugcheck_checked??0)+' / '+(scan.rugcheck_requested??0);$('scanEligible').textContent=scan.eligible_candidates??0;$('scanTime').textContent=scan.last_scan_at?new Date(scan.last_scan_at).toLocaleString():'Ожидание первого цикла';$('scanDuration').textContent=scan.last_scan_duration_ms==null?'—':scan.last_scan_duration_ms+' мс';$('scanTrades').textContent=(scan.paper_buys_last_scan??0)+' / '+(scan.paper_sells_last_scan??0);$('scanMissingPrices').textContent=scan.open_positions_missing_market_data??0;renderList('scanRejections',Object.entries(scan.rejected_by_reason||{}).sort((a,b)=>b[1]-a[1]),entry=>textNode('div','item',entry[0]+' — '+entry[1]));renderList('scanTopRejected',scan.top_candidate_rejections||[],item=>textNode('div','item',(item.symbol||'TOKEN')+' · score '+item.score+' · '+(item.reasons||[]).join('; ')));renderList('scanPaperEvents',(d.recent_events||[]).filter(event=>event.kind==='trade').slice(0,6),event=>textNode('div','item',event.message));showError('scanError',scan.last_error||scan.market_error||'');$('equity').textContent=money(d.equity_usd??50);$('pnl').textContent=money(d.pnl_usd);$('pnl').className='value '+(Number(d.pnl_usd||0)>=0?'positive':'');$('positionsCount').textContent=(d.positions||[]).length+' / 3';$('botState').textContent=d.bot_running?'работает':'остановлен';
renderList('market',(m.pairs||[]).slice(0,20),p=>{const row=textNode('div','item','');const left=textNode('div','','');left.append(textNode('div','symbol',(p.symbol||'TOKEN')+' · '+(p.name||'')),textNode('div','small','Score '+(p.score??'—')+' · Liquidity '+money(p.liquidity_usd)));if(p.risk_flags?.length)left.append(textNode('div','small',p.risk_flags.slice(0,3).join(' · ')));row.append(left,textNode('strong','',money(p.price_usd)));return row});
renderList('positions',d.positions||[],p=>{const row=textNode('div','item','');row.append(textNode('strong','',p.symbol||'Token'),textNode('span','',money(Number(p.current_price??p.current_price_usd??0)*Number(p.quantity||0))));return row});
renderList('events',d.recent_events||[],e=>textNode('div','item',e.message||'Event'));
if(m.error)showError('dashError','Рынок: '+m.error);
}catch(e){showError('dashError',e.message);if(/401|unauthorized/i.test(e.message)){token=null;sessionStorage.removeItem('mt_token');showAuth()}}}
function showAuth(){$('auth').classList.remove('hidden');$('dashboard').classList.add('hidden')}
function showDashboard(){$('auth').classList.add('hidden');$('dashboard').classList.remove('hidden')}
$('authForm').addEventListener('submit',async e=>{e.preventDefault();setBusy(true);showError('authError','');try{const d=await api(registerMode?'/auth/register':'/auth/login',{method:'POST',body:JSON.stringify({email:$('email').value.trim(),password:$('password').value})});token=d.access_token;sessionStorage.setItem('mt_token',token);$('password').value='';showDashboard();await load()}catch(e){showError('authError',e.message)}finally{setBusy(false)}});
$('modeSwitch').onclick=()=>{registerMode=!registerMode;$('authTitle').textContent=registerMode?'Создать аккаунт':'Вход в аккаунт';$('authSubmit').textContent=registerMode?'Зарегистрироваться':'Войти';$('modeSwitch').textContent=registerMode?'Уже есть аккаунт? Войти':'Нет аккаунта? Создать';$('password').placeholder=registerMode?'Пароль (от 12 символов)':'Пароль'};
$('tgLogin').onclick=async()=>{setBusy(true);try{const d=await api('/auth/telegram/exchange',{method:'POST',body:JSON.stringify({code:$('tgCode').value.trim()})});token=d.access_token;sessionStorage.setItem('mt_token',token);$('tgCode').value='';showDashboard();await load()}catch(e){showError('authError',e.message)}finally{setBusy(false)}};
async function botAction(path){setBusy(true);try{await api(path,{method:'POST'});await load()}catch(e){showError('dashError',e.message)}finally{setBusy(false)}}
$('start').onclick=()=>botAction('/bot/start');$('stop').onclick=()=>botAction('/bot/stop');$('refresh').onclick=()=>load();
$('logout').onclick=()=>{token=null;sessionStorage.removeItem('mt_token');showAuth()};
$('linkTelegram').onclick=async()=>{setBusy(true);try{const d=await api('/telegram/link-code',{method:'POST'});window.location.href=d.bot_url}catch(e){showError('dashError',e.message)}finally{setBusy(false)}};
if(token){showDashboard();load()}else showAuth();
</script></body></html>"""


@app.get("/app", response_class=HTMLResponse)
def web_dashboard():
    return HTMLResponse(WEB_APP_HTML)
