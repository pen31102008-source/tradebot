import asyncio
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware

from .auth import auth_store, ensure_auth_secret, get_current_user, issue_token_response, verify_password
from .config import settings
from .engine import PaperEngine
from .market import discover_solana_pairs
from .schemas import Credentials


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


@app.post("/auth/register", status_code=status.HTTP_201_CREATED)
def register(credentials: Credentials):
    ensure_auth_secret()
    user = auth_store.create_user(credentials.email, credentials.password)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists",
        )
    return issue_token_response(user)


@app.post("/auth/login")
def login(credentials: Credentials):
    ensure_auth_secret()
    user_record = auth_store.get_user_by_email(credentials.email)
    if user_record is None or not verify_password(
        credentials.password, user_record["password_hash"]
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    user = {key: user_record[key] for key in ("id", "email", "created_at")}
    return issue_token_response(user)


@app.get("/auth/me")
def me(user: dict = Depends(get_current_user)):
    return user


@app.get("/dashboard")
def dashboard(user: dict = Depends(get_current_user)):
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="User-isolated trading accounts are not ready yet; trading controls are temporarily disabled.",
    )


@app.get("/market")
def market():
    return {"pairs": [p.model_dump() for p in market_cache], "error": market_error}


@app.post("/bot/start")
def start(user: dict = Depends(get_current_user)):
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Trading is disabled until per-user portfolios and permissions are implemented.",
    )


@app.post("/bot/stop")
def stop(user: dict = Depends(get_current_user)):
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Trading is disabled until per-user portfolios and permissions are implemented.",
    )


@app.get("/settings")
def get_settings(user: dict = Depends(get_current_user)):
    return {
        "network": "Solana",
        "mode": "PAPER",
        "starting_balance_usd": settings.starting_balance_usd,
        "live_trading_enabled": False,
    }
