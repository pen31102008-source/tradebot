from fastapi.testclient import TestClient


def test_paper_defaults():
    from app.config import settings

    assert settings.starting_balance_usd == 50
    assert settings.auto_paper_enabled is True


def test_cors_does_not_allow_every_origin():
    from app.main import app

    cors = next(
        middleware
        for middleware in app.user_middleware
        if middleware.cls.__name__ == "CORSMiddleware"
    )
    assert "*" not in cors.kwargs["allow_origins"]
    assert cors.kwargs["allow_methods"] == ["GET", "POST", "OPTIONS"]


def test_auth_register_login_and_me(tmp_path, monkeypatch):
    from app import auth
    from app.config import settings
    from app.main import app
    import app.main as main_module

    test_store = auth.AuthStore(str(tmp_path / "auth.db"))
    monkeypatch.setattr(auth, "auth_store", test_store)
    monkeypatch.setattr(main_module, "auth_store", test_store)
    monkeypatch.setattr(settings, "auth_secret_key", "test-secret-key-long-enough-for-tests")

    client = TestClient(app)
    payload = {
        "email": "Trader@example.com",
        "password": "correct-horse-battery-staple",
    }
    registered = client.post("/auth/register", json=payload)
    assert registered.status_code == 201
    token = registered.json()["access_token"]

    duplicate = client.post("/auth/register", json=payload)
    assert duplicate.status_code == 409

    login = client.post("/auth/login", json=payload)
    assert login.status_code == 200
    assert login.json()["user"]["email"] == "trader@example.com"

    profile = client.get(
        "/auth/me", headers={"Authorization": f"Bearer {token}"}
    )
    assert profile.status_code == 200
    assert profile.json()["email"] == "trader@example.com"


def test_invalid_email_is_rejected_as_validation_error():
    from app.main import app

    response = TestClient(app).post(
        "/auth/register",
        json={"email": "not-an-email", "password": "correct-horse-battery-staple"},
    )
    assert response.status_code == 422


def test_auth_refuses_missing_signing_secret(monkeypatch):
    from app.config import settings
    from app.main import app

    monkeypatch.setattr(settings, "auth_secret_key", "")
    response = TestClient(app).post(
        "/auth/register",
        json={"email": "new@example.com", "password": "correct-horse-battery-staple"},
    )
    assert response.status_code == 503


def test_private_profile_requires_bearer_token():
    from app.main import app

    response = TestClient(app).get("/auth/me")
    assert response.status_code == 401


def test_trading_controls_are_disabled_until_user_isolation():
    from app.main import app

    response = TestClient(app).post("/bot/start")
    assert response.status_code == 401


def test_tenant_schema_has_user_scoped_foreign_keys(tmp_path):
    from sqlalchemy import create_engine, inspect
    from app.db import Base
    from app import db_models  # noqa: F401

    engine = create_engine(f"sqlite:///{tmp_path / 'tenant.db'}")
    Base.metadata.create_all(engine)
    inspector = inspect(engine)
    assert set(inspector.get_table_names()) >= {
        "users", "portfolios", "positions", "trade_events",
        "user_settings", "telegram_links", "notification_preferences",
    }
    portfolio_fks = inspector.get_foreign_keys("portfolios")
    assert any(fk["referred_table"] == "users" for fk in portfolio_fks)
    position_fks = inspector.get_foreign_keys("positions")
    assert any(fk["referred_table"] == "portfolios" for fk in position_fks)
    engine.dispose()

def test_two_users_get_separate_paper_portfolios(tmp_path):
    from types import SimpleNamespace
    from sqlalchemy import select
    from app.auth import AuthStore
    from app.db_models import Portfolio, Position
    from app.portfolio_engine import process_paper_tick, dashboard_for_user

    store = AuthStore(str(tmp_path / "multi-user.db"))
    first = store.create_user("first@example.com", "first-password-long")
    second = store.create_user("second@example.com", "second-password-long")
    with store.sessions() as db:
        portfolios = db.scalars(select(Portfolio).order_by(Portfolio.user_id)).all()
        assert len(portfolios) == 2
        for portfolio in portfolios:
            portfolio.is_running = True
        db.commit()

    pair = SimpleNamespace(address="token-address-1", symbol="TEST", price_usd=1.0, liquidity_usd=50000, volume_24h_usd=20000, score=90, rugcheck_score=10, holder_data_available=True, risk_blocked=False, mint_authority_active=False, freeze_authority_active=False, lp_locked_pct=100)
    with store.sessions() as db:
        notifications = process_paper_tick(db, [pair])
        assert len([n for n in notifications if n[1] == "trade_opened"]) == 2
        first_dash = dashboard_for_user(db, first["id"])
        second_dash = dashboard_for_user(db, second["id"])
        assert first_dash["balance_usd"] == 47.5
        assert second_dash["balance_usd"] == 47.5
        assert len(first_dash["positions"]) == 1
        assert len(second_dash["positions"]) == 1
        first_portfolio = db.scalar(select(Portfolio).where(Portfolio.user_id == first["id"]))
        second_portfolio = db.scalar(select(Portfolio).where(Portfolio.user_id == second["id"]))
        assert first_portfolio.id != second_portfolio.id
        assert first_portfolio.cash_balance_usd == second_portfolio.cash_balance_usd


def test_composite_score_uses_rugcheck_holder_and_authority_signals():
    from app.market import _apply_rugcheck
    from app.models import Pair

    pair = Pair(address="mint", symbol="TST", name="Test", price_usd=1, score=55)
    report = {
        "score_normalised": 20,
        "lpLockedPct": 10,
        "mintAuthority": "active-authority",
        "freezeAuthority": None,
        "topHolders": [{"pct": 30}, {"pct": 20}, {"pct": 10}, {"pct": 5}],
        "risks": [{"name": "Mutable metadata", "level": "warn"}],
    }
    _apply_rugcheck(pair, report)
    assert pair.rugcheck_score == 20
    assert pair.top10_holder_pct == 65
    assert pair.holder_data_available is True
    assert pair.mint_authority_active is True
    assert pair.freeze_authority_active is False
    assert "high top 10 holder concentration" in pair.risk_flags
    assert "mint authority is active" in pair.risk_flags


def test_composite_score_is_bounded_by_discovery_pipeline():
    from app.market import _base_score
    from app.models import Pair

    pair = Pair(address="mint", symbol="TST", name="Test", price_usd=1, liquidity_usd=50000, volume_24h_usd=200000, token_age_hours=48, change_24h_pct=10)
    assert _base_score(pair) == 55


def test_user_settings_and_notifications_are_scoped(tmp_path, monkeypatch):
    from app import auth
    from app.auth import AuthStore
    from app.config import settings
    from app.db import get_db
    from app.main import app
    import app.main as main_module

    store = AuthStore(str(tmp_path / "settings.db"))
    user = store.create_user("settings@example.com", "settings-password-long")
    monkeypatch.setattr(auth, "auth_store", store)
    monkeypatch.setattr(main_module, "auth_store", store)
    monkeypatch.setattr(settings, "auth_secret_key", "test-secret-key-long-enough-for-tests")

    def override_db():
        with store.sessions() as db:
            yield db

    app.dependency_overrides[get_db] = override_db
    try:
        client = TestClient(app)
        token = auth.create_access_token(user)[0]
        headers = {"Authorization": f"Bearer {token}"}
        changed = client.put("/settings", headers=headers, json={
            "max_position_pct": 0.03,
            "max_open_positions": 2,
            "daily_loss_limit_pct": 0.08,
            "stop_loss_pct": 0.10,
            "take_profit_pct": 0.30,
            "auto_paper_enabled": True,
        })
        assert changed.status_code == 200
        assert changed.json()["max_open_positions"] == 2
        prefs = client.put("/notifications", headers=headers, json={"new_tokens": False})
        assert prefs.status_code == 200
        assert prefs.json()["new_tokens"] is False
        assert prefs.json()["trade_opened"] is True
    finally:
        app.dependency_overrides.clear()


def test_telegram_login_code_is_one_time(tmp_path, monkeypatch):
    import hashlib
    from datetime import datetime, timedelta, timezone
    from app import auth
    from app.auth import AuthStore
    from app.config import settings
    from app.db import get_db
    from app.db_models import TelegramLink
    from app.main import app
    import app.main as main_module

    store = AuthStore(str(tmp_path / "telegram.db"))
    user = store.create_user("telegram@example.com", "telegram-password-long")
    code = "one-time-telegram-code"
    with store.sessions.begin() as db:
        link = db.query(TelegramLink).filter_by(user_id=user["id"]).one()
        link.login_code_hash = hashlib.sha256(code.encode()).hexdigest()
        link.login_code_expires_at = datetime.now(timezone.utc) + timedelta(minutes=5)
    monkeypatch.setattr(auth, "auth_store", store)
    monkeypatch.setattr(main_module, "auth_store", store)
    monkeypatch.setattr(settings, "auth_secret_key", "test-secret-key-long-enough-for-tests")
    monkeypatch.setattr(settings, "telegram_bot_token", "configured-test-token")

    def override_db():
        with store.sessions() as db:
            yield db

    app.dependency_overrides[get_db] = override_db
    try:
        client = TestClient(app)
        first = client.post("/auth/telegram/exchange", json={"code": code})
        assert first.status_code == 200
        assert first.json()["token_type"] == "bearer"
        second = client.post("/auth/telegram/exchange", json={"code": code})
        assert second.status_code == 401
    finally:
        app.dependency_overrides.clear()


def test_paper_engine_skips_hard_blocked_token(tmp_path):
    from types import SimpleNamespace
    from sqlalchemy import select
    from app.auth import AuthStore
    from app.db_models import Portfolio
    from app.portfolio_engine import process_paper_tick, dashboard_for_user

    store = AuthStore(str(tmp_path / "blocked-token.db"))
    user = store.create_user("blocked@example.com", "blocked-password-long")
    with store.sessions() as db:
        portfolio = db.scalar(select(Portfolio).where(Portfolio.user_id == user["id"]))
        portfolio.is_running = True
        db.commit()
        risky_pair = SimpleNamespace(
            address="risky-mint", symbol="RISK", price_usd=1.0,
            liquidity_usd=50000, volume_24h_usd=20000, score=95,
            risk_blocked=True, rugcheck_score=5, holder_data_available=True,
            mint_authority_active=False, freeze_authority_active=False, lp_locked_pct=100,
        )
        notifications = process_paper_tick(db, [risky_pair])
        dashboard = dashboard_for_user(db, user["id"])
        assert notifications == []
        assert dashboard["positions"] == []
        assert dashboard["balance_usd"] == 50



def test_paper_trade_closes_at_take_profit_and_stop_loss(tmp_path):
    from types import SimpleNamespace
    import pytest
    from sqlalchemy import select
    from app.auth import AuthStore
    from app.db_models import Portfolio, Position
    from app.portfolio_engine import process_paper_tick, dashboard_for_user

    @pytest.mark.parametrize("exit_price, expected_cash, expected_reason", [
        (1.25, 50.625, "take profit"),
        (0.88, 49.70, "stop loss"),
    ])
    def run_case(tmp_path, exit_price, expected_cash, expected_reason):
        store = AuthStore(str(tmp_path / f"exit-{exit_price}.db"))
        user = store.create_user(f"exit-{exit_price}@example.com", "exit-test-password")
        pair = SimpleNamespace(
            address="mint-exit", symbol="EXIT", price_usd=1.0,
            liquidity_usd=50000, volume_24h_usd=20000, score=90,
            risk_blocked=False, rugcheck_score=10, holder_data_available=True,
            mint_authority_active=False, freeze_authority_active=False, lp_locked_pct=100,
        )
        with store.sessions() as db:
            portfolio = db.scalar(select(Portfolio).where(Portfolio.user_id == user["id"]))
            portfolio.is_running = True
            db.commit()
            opened = process_paper_tick(db, [pair])
            assert any(item[1] == "trade_opened" for item in opened)
            position = db.scalar(select(Position).where(Position.portfolio_id == portfolio.id, Position.status == "OPEN"))
            assert position is not None
            pair.price_usd = exit_price
            closed = process_paper_tick(db, [pair])
            assert any(item[1] == "trade_closed" for item in closed)
            dashboard = dashboard_for_user(db, user["id"])
            assert dashboard["positions"] == []
            assert dashboard["balance_usd"] == pytest.approx(expected_cash)
            assert any(expected_reason in event["message"] for event in dashboard["recent_events"])

    run_case(tmp_path, 1.25, 50.625, "take profit")
    run_case(tmp_path, 0.88, 49.70, "stop loss")


def test_paper_engine_rejects_tokens_with_unknown_safety_data(tmp_path):
    from types import SimpleNamespace
    from sqlalchemy import select
    from app.auth import AuthStore
    from app.db_models import Portfolio
    from app.portfolio_engine import process_paper_tick, dashboard_for_user

    store = AuthStore(str(tmp_path / "unknown-safety.db"))
    user = store.create_user("unknown-safety@example.com", "unknown-safety-password")
    with store.sessions() as db:
        portfolio = db.scalar(select(Portfolio).where(Portfolio.user_id == user["id"]))
        portfolio.is_running = True
        db.commit()
        base = dict(
            address="uncertain-mint", symbol="UNC", price_usd=1.0,
            liquidity_usd=50000, volume_24h_usd=20000, score=90,
            risk_blocked=False, rugcheck_score=10, holder_data_available=True,
            mint_authority_active=False, freeze_authority_active=False, lp_locked_pct=100,
        )
        for field in ("rugcheck_score", "mint_authority_active", "freeze_authority_active", "lp_locked_pct"):
            candidate = SimpleNamespace(**{**base, field: None})
            assert process_paper_tick(db, [candidate]) == []
            dashboard = dashboard_for_user(db, user["id"])
            assert dashboard["positions"] == []
            assert dashboard["balance_usd"] == 50
