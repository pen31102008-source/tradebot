# Solana Memecoin Trader

Mobile-first Expo app + FastAPI backend. **Paper trading only**: the $50 balance is virtual; no wallet keys or on-chain transactions are used.

## Render deployment
Use Render Blueprint with `render.yaml` at repository root. The service runs from `backend/`, exposes `/health`, and stores SQLite at `/var/data/trader.db` on a persistent disk. Starter plan required for persistent disk.

## Local backend
```bash
cd backend
python -m venv .venv
# activate the environment, then:
pip install -r requirements.txt
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

## Mobile
```bash
cd mobile
npm install
npx expo start
```
Set `EXPO_PUBLIC_API_URL` to the backend URL. This is a prototype: token discovery and paper fills are not an audit or a promise of execution quality. Do not add seed phrases or private keys.