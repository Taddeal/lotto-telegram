# Telegram Mini App Lottery (Mesob Equb v2) — Architecture Specification

> Built in `miniapp/` alongside the preserved v1 bot at the repository root.

## 1. Key Capabilities

- **Telegram Mini App SPA (React + TypeScript + Vite + Tailwind CSS):** Served directly by FastAPI with `Telegram.WebApp` `initData` HMAC-SHA256 verification, English & Amharic (`አማርኛ`) language switcher, and Light/Dark theme toggle.
- **Phone-First Verification:** Bot `/start` requires `Share My Phone Number` (`request_contact=True`) before launching the Mini App; Mini App also supports `WebApp.requestContact()` fallback if opened directly.
- **Wallet Ledger (`Main` + `Reserved`, No Bonus):**
  - **Deposits:** Automated Telebirr `127` SMS Forwarder webhook (`POST /webhooks/sms[/{token}]`, zero headers, optional URL token) credits exact received SMS amounts directly to the matching user's `main_balance_minor`, plus Two-Way `Tx ID` claiming and manual screenshot upload fallback.
  - **Withdrawals:** Configurable minimum (`MIN_WITHDRAWAL_MINOR`, default `50000` = `500 Br`). Locks funds from `main` -> `reserved` while an admin manually sends Telebirr and clicks Approve/Reject.
- **Rooms, Instant Balance-Checked Buying & Admin Phone Reservations:**
  - Admins create and start rooms with fixed prize tiers (`#1`, `#2`, ...) and countdown timers.
  - Users preview/pick numbers and buy **instantly** when `main_balance_minor >= total` (if insufficient, numbers are NOT locked and the UI prompts to deposit the shortfall).
  - Admins can reserve numbers for offline phone buyers as **`Payment Accepted`** (sold immediately) or **`Not Accepted`** (10-minute hold requiring admin re-verification or acceptance before auto-release).
- **Admin Draw Entry & Video Evidence:**
  - Admins enter winning ticket number(s) per rank, automatically crediting wallet winners and flagging offline phone-sale winners as **`offline_payout_needed`**.
  - Admins attach a YouTube link (or Telegram video `file_id` / MP4 URL) played directly inside the participant History `Watch Video` modal.
