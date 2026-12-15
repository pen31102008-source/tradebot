def test_paper_defaults():
    from app.config import settings
    assert settings.starting_balance_usd == 50
    assert settings.auto_paper_enabled is True
