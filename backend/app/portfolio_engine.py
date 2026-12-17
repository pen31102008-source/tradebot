from datetime import datetime, timedelta, timezone
from decimal import Decimal
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import settings
from .db_models import Portfolio, Position, TradeEvent, UserSettings
from .market import paper_entry_reasons


def _d(value) -> Decimal:
    return Decimal(str(value))


def _cost_rates() -> tuple[Decimal, Decimal]:
    fee = max(0, min(settings.paper_fee_bps, 500)) / Decimal("10000")
    slippage = max(0, min(settings.paper_slippage_bps, 500)) / Decimal("10000")
    return Decimal(str(fee)), Decimal(str(slippage))


def _net_liquidation_value(position: Position, price: Decimal) -> Decimal:
    fee, slippage = _cost_rates()
    return _d(position.quantity) * price * (Decimal("1") - slippage) * (Decimal("1") - fee)


def _event(db: Session, portfolio_id: str, kind: str, message: str, token_address=None, amount=None):
    db.add(TradeEvent(portfolio_id=portfolio_id, kind=kind, message=message, token_address=token_address, amount_usd=amount))


def process_paper_tick(db: Session, pairs: list) -> list[tuple[str, str, str]]:
    notifications = []
    by_address = {pair.address: pair for pair in pairs}
    portfolios = db.scalars(select(Portfolio).where(Portfolio.is_running.is_(True))).all()
    fee, slippage = _cost_rates()
    for portfolio in portfolios:
        prefs = db.scalar(select(UserSettings).where(UserSettings.user_id == portfolio.user_id))
        if prefs is None:
            portfolio.is_running = False
            continue
        positions = db.scalars(select(Position).where(Position.portfolio_id == portfolio.id, Position.status == "OPEN")).all()
        for position in positions:
            pair = by_address.get(position.token_address)
            if pair is None or pair.price_usd <= 0:
                continue
            price = _d(pair.price_usd)
            position.current_price_usd = price
            change = price / _d(position.entry_price_usd) - Decimal("1")
            if change <= -_d(prefs.stop_loss_pct) or change >= _d(prefs.take_profit_pct):
                proceeds = _net_liquidation_value(position, price)
                portfolio.cash_balance_usd = _d(portfolio.cash_balance_usd) + proceeds
                position.status = "CLOSED"
                position.closed_at = datetime.now(timezone.utc)
                exit_reason = "stop loss" if change <= -_d(prefs.stop_loss_pct) else "take profit"
                message = f"Paper exit {position.symbol}: {exit_reason}; net proceeds after estimated fees/slippage \${float(proceeds):.4f}"
                _event(db, portfolio.id, "trade", message, position.token_address, proceeds)
                notifications.append((portfolio.user_id, "trade_closed", message))
                notifications.append((portfolio.user_id, "stop_loss_take_profit", message))
        db.flush()
        open_positions = db.scalars(select(Position).where(Position.portfolio_id == portfolio.id, Position.status == "OPEN")).all()
        equity = _d(portfolio.cash_balance_usd) + sum((_net_liquidation_value(p, _d(p.current_price_usd)) for p in open_positions), Decimal("0"))
        today = datetime.now(timezone.utc).date()
        if portfolio.risk_day != today:
            portfolio.risk_day = today
            portfolio.daily_start_equity_usd = equity
        if equity <= _d(portfolio.daily_start_equity_usd) * (Decimal("1") - _d(prefs.daily_loss_limit_pct)):
            portfolio.is_running = False
            message = "Daily loss limit reached; paper bot stopped"
            _event(db, portfolio.id, "warning", message)
            notifications.append((portfolio.user_id, "errors_and_stops", message))
            continue
        if not prefs.auto_paper_enabled or len(open_positions) >= prefs.max_open_positions:
            continue
        # A four-hour mint-address cooldown avoids rapid churn and symbol collisions.
        cooldown_cutoff = datetime.now(timezone.utc) - timedelta(hours=4)
        recently_closed = db.scalars(
            select(Position.token_address).where(
                Position.portfolio_id == portfolio.id,
                Position.status == "CLOSED",
                Position.closed_at >= cooldown_cutoff,
            )
        ).all()
        open_addresses = {p.token_address for p in open_positions} | set(recently_closed)
        amount = _d(portfolio.starting_balance_usd) * _d(prefs.max_position_pct)
        for pair in pairs:
            if pair.address in open_addresses or paper_entry_reasons(pair):
                continue
            entry_fee = amount * fee
            if _d(portfolio.cash_balance_usd) < amount + entry_fee:
                break
            price = _d(pair.price_usd)
            quantity = amount * (Decimal("1") - slippage) / price
            portfolio.cash_balance_usd = _d(portfolio.cash_balance_usd) - amount - entry_fee
            db.add(Position(portfolio_id=portfolio.id, token_address=pair.address, symbol=pair.symbol, entry_price_usd=price, current_price_usd=price, quantity=quantity, invested_usd=amount, status="OPEN"))
            message = f"Paper buy {pair.symbol} for \${float(amount):.2f}; estimated entry costs \${float(entry_fee + amount * slippage):.4f}"
            _event(db, portfolio.id, "trade", message, pair.address, amount)
            notifications.append((portfolio.user_id, "trade_opened", message))
            break
    db.commit()
    return notifications


def dashboard_for_user(db: Session, user_id: str) -> dict:
    portfolio = db.scalar(select(Portfolio).where(Portfolio.user_id == user_id))
    if portfolio is None:
        return {"mode": "PAPER", "bot_running": False, "balance_usd": settings.starting_balance_usd, "equity_usd": settings.starting_balance_usd, "pnl_usd": 0, "pnl_pct": 0, "positions": [], "recent_events": []}
    positions = db.scalars(select(Position).where(Position.portfolio_id == portfolio.id, Position.status == "OPEN")).all()
    events = db.scalars(select(TradeEvent).where(TradeEvent.portfolio_id == portfolio.id).order_by(TradeEvent.created_at.desc()).limit(12)).all()
    cash = _d(portfolio.cash_balance_usd)
    equity = cash + sum((_net_liquidation_value(p, _d(p.current_price_usd)) for p in positions), Decimal("0"))
    pnl = equity - _d(portfolio.starting_balance_usd)
    return {
        "mode": "PAPER", "bot_running": portfolio.is_running,
        "balance_usd": round(float(cash), 2), "equity_usd": round(float(equity), 2),
        "pnl_usd": round(float(pnl), 2),
        "pnl_pct": round(float(pnl / _d(portfolio.starting_balance_usd) * 100), 2) if portfolio.starting_balance_usd else 0,
        "positions": [{"address": p.token_address, "symbol": p.symbol, "entry_price": float(p.entry_price_usd), "current_price": float(p.current_price_usd), "quantity": float(p.quantity), "invested_usd": float(p.invested_usd)} for p in positions],
        "recent_events": [{"id": e.id, "message": e.message, "kind": e.kind, "created_at": e.created_at.isoformat()} for e in events],
    }
