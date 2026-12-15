# Solana Memecoin Trader

Mobile-first Expo app + FastAPI backend. **Paper trading only**: the $50 balance is virtual; no blockchain transactions are signed or sent. The app does not request or store seed phrases/private keys. Live execution is intentionally not implemented.

## Free Render deployment

1. Merge the Render setup pull request into `main`.
2. In Render, choose **New → Blueprint** and connect this repository.
3. Render reads `render.yaml` and creates a **Free** web service.

**Free-tier limitations:** the service may spin down after inactivity, the first request after sleep can be slow, and its filesystem is ephemeral. The SQLite database is stored at `/tmp/trader.db`; its contents (including paper balance and positions) can be lost when the service restarts or redeploys. There is no persistent disk in this free configuration.

## Run backend locally

```bash
cd backend
python -m venv .venv
# activate the environment, then:
pip install -r requirements.txt
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

API docs: http://localhost:8000/docs

## Run mobile app

```bash
cd mobile
npm install
```

Set `EXPO_PUBLIC_API_URL` to your backend URL (for local testing use your computer's LAN IP), then run:

```bash
npx expo start
```

Install Expo Go on your phone and scan the QR code. Phone and computer must share a network for local testing.

Token discovery and the simple score/risk flags are not a security audit and do not guarantee token safety or trading performance. This project is a prototype and has not been fully production-tested. Never put wallet seed phrases or private keys in the app, repository, or Render environment.
