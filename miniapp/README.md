# Sheger Equb Telegram Mini App

Telegram Mini App + FastAPI backend featuring a Telebirr-integrated wallet (`Main` + `Reserved`), multi-room fixed-prize Equb rounds, admin phone reservations (`10-min` unaccepted holds), admin-entered draw winners, offline payout tracking, and YouTube/Telegram video evidence playback.

## Local Setup

```bash
cd miniapp
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
npm --prefix frontend install
npm --prefix frontend run build
copy .env.example .env
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

## Run Tests

```bash
cd miniapp
.\.venv\Scripts\python.exe -m pytest -v
```
