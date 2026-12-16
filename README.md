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

## VPS deployment (primary)

The repository now includes a Docker Compose deployment with FastAPI, PostgreSQL, and Caddy-managed HTTPS. It is designed for a small Linux VPS and uses a persistent Docker volume for PostgreSQL.

1. Provision an Ubuntu 24.04 ARM64 or AMD64 VPS. Oracle Cloud Always Free currently offers an eligible Ampere A1 allowance equivalent to up to 2 OCPUs and 12 GB RAM per month in the account's home region. Capacity is not guaranteed; if OCI reports `out of host capacity`, try another availability domain or wait.
2. Point a DNS A record such as `api.example.com` to the VPS public IP. If you do not own a domain, DuckDNS offers free subdomains; create one and point it at the VPS IP. Open inbound TCP ports 22, 80, and 443 in the cloud firewall and OS firewall.
3. Install Docker Engine and the Docker Compose plugin, then clone this repository on the VPS.
4. Copy `.env.vps.example` to `.env`. Set `DOMAIN`, a long hex `POSTGRES_PASSWORD`, and a unique random `AUTH_SECRET_KEY` (at least 32 characters). Keep `.env` private and never commit it.
5. Start the stack from the repository root with `docker compose up -d --build`.
6. Check `https://YOUR_DOMAIN/health`. PostgreSQL data persists in the `postgres_data` Docker volume. Create a compressed backup with `bash scripts/backup-db.sh` and store it off the VPS; the script writes into `backups/`. To restore a backup, stop the API with `docker compose stop api`, then run `gunzip -c backups/FILE.sql.gz | docker compose exec -T db psql -U tradebot -d tradebot`, and restart the API. After pulling updates, run `bash scripts/update-vps.sh`.
7. Set the mobile app's `EXPO_PUBLIC_API_URL` to `https://YOUR_DOMAIN` before building/running Expo.

Generate secrets on the VPS with `openssl rand -hex 32`. For Telegram, create a bot with @BotFather, fill in the three Telegram variables, redeploy, and register the webhook with Telegram's `setWebhook` endpoint using `https://YOUR_DOMAIN/telegram/webhook` and the same `TELEGRAM_WEBHOOK_SECRET` as `secret_token`.

For Telegram webhook registration, run this from a shell where the bot token and webhook secret are set: `curl -X POST "https://api.telegram.org/bot$TELEGRAM_BOT_TOKEN/setWebhook" -d "url=https://YOUR_DOMAIN/telegram/webhook" -d "secret_token=$TELEGRAM_WEBHOOK_SECRET"`.

Oracle's Always Free capacity and account eligibility are not guaranteed. The free VM allowance is documented by Oracle, but a free VPS is not a service-level guarantee.

### Render demo deployment

A `render.yaml` Blueprint is included for a low-cost demonstration deployment. It deliberately sets `autoDeploy: false` and requires `DATABASE_URL` to be supplied during the initial Blueprint setup. Use a persistent external PostgreSQL provider such as Neon; do not point this deployment at SQLite on `/tmp`, because Render's local filesystem is ephemeral. The Blueprint generates `AUTH_SECRET_KEY` automatically. Configure `EXPO_PUBLIC_API_URL` in the mobile build with the deployed API URL. Render free web services can sleep after inactivity, so the in-process market scanner is best-effort and is not a 24/7 service. Keep the primary long-running deployment on a VPS with PostgreSQL if continuous scanning is required.

## Safety and deployment

- Configure `AUTH_SECRET_KEY` and explicit `CORS_ORIGINS` before public deployment.
- Keep the database private and back it up.
- Never store seed phrases or wallet private keys in the app, repository, or server environment.
- Live trading remains disabled until wallet signing, per-user permissions, spend limits, transaction simulation, monitoring, and an independent security review are implemented.
- This is a prototype, not financial advice or a guarantee of profit.
