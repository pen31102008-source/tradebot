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
