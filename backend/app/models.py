from pydantic import BaseModel, Field

class Pair(BaseModel):
    address: str
    symbol: str
    name: str
    price_usd: float
    liquidity_usd: float = 0
    volume_24h_usd: float = 0
    change_1h_pct: float = 0
    change_24h_pct: float = 0
    buys_1h: int = 0
    sells_1h: int = 0
    buys_24h: int = 0
    sells_24h: int = 0
    token_age_hours: float | None = None
    pair_url: str | None = None
    score: float = 0
    rugcheck_score: int | None = None
    top10_holder_pct: float | None = None
    lp_locked_pct: float | None = None
    mint_authority_active: bool | None = None
    freeze_authority_active: bool | None = None
    holder_data_available: bool = False
    risk_blocked: bool = False
    score_details: dict[str, float | None] = Field(default_factory=dict)
    risk_flags: list[str] = Field(default_factory=list)
