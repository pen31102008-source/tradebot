from pydantic import BaseModel, Field, field_validator

from .auth import validate_email


class Credentials(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=12, max_length=128)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        return validate_email(value)


class PublicUser(BaseModel):
    id: str
    email: str
    created_at: str


class TelegramCode(BaseModel):
    code: str = Field(min_length=6, max_length=64)


class UserSettingsUpdate(BaseModel):
    max_position_pct: float = Field(ge=0.01, le=0.20)
    max_open_positions: int = Field(ge=1, le=10)
    daily_loss_limit_pct: float = Field(ge=0.01, le=0.25)
    stop_loss_pct: float = Field(ge=0.01, le=0.50)
    take_profit_pct: float = Field(ge=0.02, le=5.0)
    auto_paper_enabled: bool


class NotificationPreferencesUpdate(BaseModel):
    new_tokens: bool | None = None
    trade_opened: bool | None = None
    trade_closed: bool | None = None
    stop_loss_take_profit: bool | None = None
    errors_and_stops: bool | None = None
