import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .config import settings
from .engine import PaperEngine
from .market import discover_solana_pairs


engine = PaperEngine()
market_cache = []
market_error = None


async def scanner():
    global market_cache, market_error
    while True:
        try:
            market_cache = await discover_solana_pairs()
            market_error = None
            engine.update(market_cache)
        except Exception as exc:
            market_error = str(exc)[:200]
        await asyncio.sleep(settings.scan_interval_seconds)


@asynccontextmanager
async def lifespan(app):
    task = asyncio.create_task(scanner())
    yield
    task.cancel()


app = FastAPI(title="Solana Memecoin Trader", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)


@app.get("/health")
def health():
    return {"ok": True, "mode": "PAPER", "live_trading_enabled": False}


@app.get("/dashboard")
def dashboard():
    return engine.dashboard()


@app.get("/market")
def market():
    return {"pairs": [p.model_dump() for p in market_cache], "error": market_error}


@app.post("/bot/start")
def start():
    engine.start()
    return engine.dashboard()


@app.post("/bot/stop")
def stop():
    engine.stop()
    return engine.dashboard()


@app.get("/settings")
def get_settings():
    return {
        "network": "Solana",
        "mode": "PAPER",
        "starting_balance_usd": settings.starting_balance_usd,
        "live_trading_enabled": False,
    }
