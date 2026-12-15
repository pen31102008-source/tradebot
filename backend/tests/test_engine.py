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
