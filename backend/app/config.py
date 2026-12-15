from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    starting_balance_usd: float = 50.0
    max_position_pct: float = 0.05
    max_open_positions: int = 3
    daily_loss_limit_pct: float = 0.10
    stop_loss_pct: float = 0.12
    take_profit_pct: float = 0.25
    scan_interval_seconds: int = 30
    auto_paper_enabled: bool = True
    database_path: str = "./trader.db"
    cors_origins: list[str] = [
        "http://localhost:8081",
        "http://127.0.0.1:8081",
    ]
    auth_secret_key: str = "insecure-development-secret-change-before-deploy"
    auth_token_expire_minutes: int = 30

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
