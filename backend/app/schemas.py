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
