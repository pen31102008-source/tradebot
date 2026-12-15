from pydantic import BaseModel

class Pair(BaseModel):
    address: str
    symbol: str
    name: str
    price_usd: float
    liquidity_usd: float = 0
    volume_24h_usd: float = 0
    change_1h_pct: float = 0
    pair_url: str | None = None
    score: float = 0
    risk_flags: list[str] = []
