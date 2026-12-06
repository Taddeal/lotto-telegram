# Telegram Lottery Bot

FastAPI + `python-telegram-bot` lottery platform with Telebirr SMS Forwarder auto-reconciliation, phone-first onboarding, unified hold orders, Two-Way Tx ID fallback, manual screenshot approval, and cryptographically verifiable draws.

## Quick Local Setup

```bash
python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env
```

Edit `.env` with your `TELEGRAM_BOT_TOKEN`, `ADMIN_IDS`, `ADMIN_API_KEY`, `TELEBIRR_MERCHANT_PHONE`, `TELEBIRR_MERCHANT_NAME`, and `SMS_WEBHOOK_TOKEN`.

### Run Web API + Bot

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

### Run Standalone Polling Worker

```bash
python -m app.main --bot-only
```

## SMS Forwarder Configuration

Point your Android SMS Forwarder app to **one** URL (no custom HTTP headers needed):

- `https://<your-domain>/webhooks/sms/<SMS_WEBHOOK_TOKEN>` (or `?token=<SMS_WEBHOOK_TOKEN>`)

JSON payload template:

```json
{
  "from": "%from%",
  "text": "%text%",
  "sentStamp": %sentStamp%,
  "receivedStamp": %receivedStamp%,
  "sim": "%sim%"
}
```

## Run Tests

```bash
pytest -v
```
