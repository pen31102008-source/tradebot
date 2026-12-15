# Solana Memecoin Trader

Mobile-first Expo app + FastAPI backend for Solana token discovery and **paper trading only**. The default virtual balance is $50. No blockchain transactions are signed or sent, and the application never asks for wallet seed phrases or private keys.

## Current functionality

- Email registration and login with Argon2 password hashing and expiring JWT bearer tokens.
- Session tokens stored on mobile using Expo SecureStore.
- Per-user paper portfolios, balances, positions, settings, and trade-event history.
- Solana token discovery through DexScreener with a 0–100 composite screening score using liquidity, volume, pair age, price momentum, RugCheck risks, reported holder concentration, LP lock coverage, and mint/freeze authorities.
- Automated paper entries/exits with configurable position sizing, stop-loss, take-profit, and daily loss stop.
- REST API and mobile dashboard.
- PostgreSQL support through SQLAlchemy + Alembic migrations; SQLite is supported for local development and temporary demos.

Live trading is deliberately disabled. The composite score is a rule-based screening heuristic, not a machine-learning prediction or a security audit. RugCheck and market data may be missing, cached, or delayed; missing checks are flagged rather than treated as safe.

## Backend setup

```bash
cd backend
python -m venv .venv
# activate the environment
pip install -r requirements.txt
cp .env.example .env
```

Set a unique JWT secret of at least 32 characters in `.env`. For local development, the default SQLite URL is sufficient:

```env
DATABASE_URL=sqlite:///./trader.db
AUTH_SECRET_KEY=replace-this-with-a-long-random-secret
```

For persistent hosting, set `DATABASE_URL` to a PostgreSQL connection string. The application normalizes Render-style `postgres://` URLs to the psycopg 3 SQLAlchemy driver. Run migrations from the backend directory:

```bash
alembic upgrade head
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

API docs: http://localhost:8000/docs

## Mobile app

```bash
cd mobile
npm install
```

Set `EXPO_PUBLIC_API_URL` to the backend URL (for local phone testing, use the computer's LAN IP), then run:

```bash
npx expo start
```

Install Expo Go on your phone and scan the QR code. The app supports email registration/login and stores the access token in the device secure store. Telegram login is available after linking an account to your bot.

## Telegram bot setup

1. Create a bot with Telegram @BotFather and set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_BOT_USERNAME` in the backend environment.
2. Set `TELEGRAM_WEBHOOK_SECRET` to a random value of at least 32 characters.
3. Configure the Telegram webhook to `https://YOUR_API_HOST/telegram/webhook` and pass the same secret as Telegram `secret_token` using Bot API `setWebhook`.
4. Sign in with email in the app, tap **Привязать Telegram**, and send the generated `/start CODE` deep link to your bot.
5. For later Telegram login, send `/login` to the bot and enter the one-time code on the app login screen. Codes expire after five minutes.

The bot can send new high-score token alerts and paper-trade open/close/stop notifications according to each account's notification preferences. Telegram bot setup is optional; email login and paper trading work without it.

## Free hosting notes

The Render Blueprint is configured for a free web service in Frankfurt. Free services may sleep and their local filesystem is ephemeral. The current SQLite file at `/tmp/trader.db` can be lost on restart or redeploy; this is suitable only for a demo. For durable user accounts and portfolios, connect a persistent PostgreSQL database and set `DATABASE_URL`. A genuinely free, always-on VPS or persistent database cannot be guaranteed.

## Safety and deployment

- Configure `AUTH_SECRET_KEY` and explicit `CORS_ORIGINS` before public deployment.
- Keep the database private and back it up.
- Never store seed phrases or wallet private keys in the app, repository, or server environment.
- Live trading remains disabled until wallet signing, per-user permissions, spend limits, transaction simulation, monitoring, and an independent security review are implemented.
- This is a prototype, not financial advice or a guarantee of profit.
