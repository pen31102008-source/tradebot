from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    starting_balance_usd: float = 50.0
    max_position_pct: float = 0.05
    max_open_positions: int = 3
    daily_loss_limit_pct: float = 0.10
    stop_loss_pct: float = 0.12
    take_profit_pct: float = 0.25
    scan_interval_seconds: int = 15
    paper_fee_bps: int = 60
    paper_slippage_bps: int = 100
    auto_paper_enabled: bool = True
    database_path: str = "./trader.db"
    database_url: str = "sqlite:///./trader.db"
    cors_origins: list[str] = ["http://localhost:8081", "http://127.0.0.1:8081"]
    auth_secret_key: str = ""
    auth_token_expire_minutes: int = 30
    telegram_bot_token: str = ""
    telegram_bot_username: str = ""
    telegram_webhook_secret: str = ""
    rugcheck_enabled: bool = True
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

def normalize_database_url(url: str) -> str:
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://"):]
    return url

settings = Settings()
