# Telegram Lottery Bot — Final Build & Architecture Specification

> **Purpose of this Document**  
> Complete architecture, database schema, payment/SMS reconciliation rules, Telegram bot flows, FastAPI endpoints, security guardrails, testing strategy, and deployment setup for the Telebirr-enabled Telegram Lottery Bot.

---

## 1. Project Goal

Build a **Telegram Lottery Bot + FastAPI Backend** using a **modular monolithic architecture** backed by **PostgreSQL** (with SQLite support for local development and isolated unit tests):

- **Phone-verified onboarding:** Users must verify their phone number via Telegram's native `Share Contact` button before viewing/picking numbers or placing orders.
- **Admin-configured pricing & prizes:** Admins set both **ticket (betting) price** and **winning prize** when creating a lottery.
- **Unified order & hold system:** Both single-number and multi-number selections create a `LotteryOrder` (`🟡` temporary hold with TTL and per-user anti-hoarding limits).
- **Dual order approval:**
  1. **Automatic via SMS Forwarder webhook** (`POST /webhooks/sms` / `POST /webhooks/sms/{token}`) parsing incoming Telebirr (`127`) credit SMS messages, enforcing **exact amount matching**, deduplicating by transaction number, matching via **Two-Way Tx ID** or **registered phone mask**, and auto-reclaiming expired orders when numbers are still free.
  2. **Manual admin approval** via uploaded payment screenshots or `/admin_payments` review actions inside Telegram.
- **Cryptographically secure, exactly-once draw:** `secrets.choice` winner selection over canonical JSON with SHA-256 verification proof, privacy-safe channel announcements, and private payout details to admins.

---

## 2. Tech Stack & Dependency Notes

- **Language:** Python `3.11+` (compatible with Python `3.15.2` locally and Render Python `3.12`/`3.13`/`3.14`+)
- **Web Framework:** `fastapi>=0.115.0`
- **ASGI Server:** `uvicorn[standard]>=0.32.0`
- **Telegram SDK:** `python-telegram-bot>=21.10`
- **ORM & Driver:** `sqlalchemy>=2.0.36`, `psycopg[binary]>=3.2.3`
- **Config & Env:** `pydantic>=2.10.0`, `pydantic-settings>=2.6.0`, `python-dotenv>=1.0.1`
- **Testing:** `pytest>=8.3.0`, `pytest-asyncio>=0.24.0`, `httpx>=0.27.0`

---

## 3. Repository Structure

```text
Telegram bot/
├── app/
│   ├── __init__.py
│   ├── main.py                      # FastAPI app factory, lifespan (DB init, Bot startup/outbound client), --bot-only worker
│   ├── config.py                    # Pydantic Settings, validators, credential-redacting structured JSON logger
│   ├── api/
│   │   ├── __init__.py
│   │   └── routes.py                # /health, /lotteries/*, /admin/*, /telegram/webhook, /webhooks/sms[/{token}]
│   ├── bot/
│   │   ├── __init__.py
│   │   ├── keyboards.py             # Persistent reply menu, contact-share keyboard, 5x5 grid, order & admin review buttons
│   │   └── handlers.py              # Commands, phone gate, number picker, Tx ID & screenshot handlers, admin commands
│   ├── database/
│   │   ├── __init__.py
│   │   ├── connection.py            # Engine/session factory, SQLite pragmas + RLock BEGIN IMMEDIATE, additive schema updater
│   │   └── models.py                # User, Lottery, LotteryOrder, Ticket, SmsTransaction, Draw, AuditEvent
│   └── services/
│       ├── __init__.py
│       ├── exceptions.py            # Domain exceptions + append-only record_audit_event()
│       ├── registration.py          # Telegram user registration, contact verification, E.164 normalization, salted winner mask
│       ├── lottery.py               # Admin auth (ADMIN_IDS), lottery CRUD/lifecycle, public board/status builder
│       ├── orders.py                # Unified 1..N reservation orders, TTL expiry, Tx ID claim, screenshot submit, confirm/cancel/reject
│       ├── tickets.py               # Concurrency-safe ticket issuance under row/write lock
│       ├── sms.py                   # Telebirr SMS parser, mask matcher, deduplication, auto-confirm & Option A late reclaim
│       ├── draw.py                  # secrets.choice winner selection, canonical JSON + SHA-256 proof, exactly-once draw
│       └── notifications.py         # Post-commit Telegram notifications (buyer tickets, admin alerts, channel announcements)
├── tests/
│   ├── __init__.py
│   ├── conftest.py                  # Isolated per-test SQLite fixtures
│   ├── test_registration.py
│   ├── test_lottery_and_tickets.py
│   ├── test_draw_and_concurrency.py # Includes optional TEST_POSTGRES_URL concurrency test
│   ├── test_orders_and_manual_review.py
│   ├── test_sms_webhook.py
│   ├── test_api.py
│   └── test_bot_handlers.py
├── .env.example
├── .gitignore
├── pytest.ini
├── render.yaml
├── requirements.txt
└── README.md
```

---

## 4. Configuration & Logging (`app/config.py`)

### Environment Variables (`Settings` via `BaseSettings`)

| Variable | Type / Default | Behavior & Validation |
|---|---|---|
| `APP_NAME` | `str` (`"Telegram Lottery Bot"`) | Service display name |
| `APP_ENV` | `str` (`"development"`) | Environment label |
| `LOG_LEVEL` | `str` (`"INFO"`) | Python logging level |
| `HOST` / `PORT` | `str` (`"0.0.0.0"`) / `int` (`8000`) | HTTP bind host/port |
| `DATABASE_URL` | `str` (`"sqlite:///./lottery_dev.db"`) | Normalizes `postgres://` and `postgresql://` -> `postgresql+psycopg://` |
| `TELEGRAM_BOT_TOKEN` | `Optional[str]` (`None`) | Required when `BOT_MODE != "disabled"` |
| `BOT_MODE` | `"polling" \| "webhook" \| "disabled"` (`"polling"`) | Selects bot transport |
| `TELEGRAM_ANNOUNCEMENT_CHANNEL_ID` | `Optional[str]` | `@channel` or `-100...` chat ID for draw announcements |
| `TELEGRAM_WEBHOOK_URL` | `Optional[str]` | Public HTTPS base URL for `BOT_MODE=webhook` |
| `TELEGRAM_WEBHOOK_SECRET` | `Optional[str]` | Verified via `X-Telegram-Bot-Api-Secret-Token` (`compare_digest`) |
| `SMS_WEBHOOK_TOKEN` | `Optional[str]` (`None`) | Optional short URL token (`/webhooks/sms/{token}` or `?token=...`), verified via `compare_digest`; no HTTP headers required |
| `ALLOWED_SMS_SENDERS` | `Annotated[list[str], NoDecode]` (`["127"]`) | Comma-separated or JSON list of allowed SMS sender IDs; non-matching senders are dropped safely (`200 OK`) without storing SMS text |
| `ALLOWED_SMS_SIMS` | `Annotated[list[str], NoDecode]` (`[]`) | Optional SIM slot allowlist (e.g. `sim1,sim2`); empty allows any SIM |
| `TELEBIRR_MERCHANT_PHONE` | `str` (`"09XXXXXXXX"`) | Telebirr account number displayed on user Order Cards |
| `TELEBIRR_MERCHANT_NAME` | `str` (`"Lottery Merchant"`) | Telebirr account holder name displayed on user Order Cards |
| `TELEBIRR_EXPECTED_RECEIVER_NAME` | `Optional[str]` (`None`) | Optional case-insensitive validation against `Dear <name>` in Telebirr SMS |
| `SMS_TIMEZONE_OFFSET_HOURS` | `int` (`3`) | Local timezone offset (`UTC+3` EAT) for Telebirr SMS timestamp parsing |
| `ADMIN_IDS` | `Annotated[list[int], NoDecode]` (`[]`) | Comma-separated or JSON list of numeric Telegram admin IDs (never authorize by username) |
| `ADMIN_API_KEY` | `Optional[str]` (`None`) | Verified via `X-Admin-API-Key` using `secrets.compare_digest` |
| `WINNER_HASH_SALT` | `str` (`"dev-winner-salt-change-me"`) | Secret salt for HMAC/SHA-256 `Participant #<8-char>` anonymous public IDs |
| `DEFAULT_LOTTERY_CAPACITY` | `int` (`25`) | Must be `>= 1` |
| `DEFAULT_MAX_TICKETS_PER_USER` | `Optional[int]` (`1`) | Empty string maps to `None` (unlimited up to capacity) |
| `MAX_PENDING_ORDERS_PER_USER` | `int` (`2`) | Anti-hoarding cap on simultaneous active pending orders per user per lottery |
| `ORDER_EXPIRY_MINUTES` | `int` (`10`) | Reservation TTL window for unpaid orders |
| `ADMIN_REVIEW_EXPIRY_MINUTES` | `int` (`120`) | Extended hold TTL once a user uploads a manual screenshot |
| `LATE_PAYMENT_RECLAIM_MINUTES` | `int` (`60`) | Window for Option A auto-reclaim of expired orders on late Telebirr SMS |
| `SEED_DEMO_LOTTERY` | `bool` (`False`) | Optional demo lottery seeding on empty DB |

### Structured Logging & Redaction

- Single-line JSON logs via `StructuredFormatter` (`timestamp`, `level`, `logger`, `message`, optional `context`).
- `CredentialRedactingFilter` strips Telegram bot tokens in `https://api.telegram.org/bot<TOKEN>`, DB URL passwords, and configured secrets (`TELEGRAM_BOT_TOKEN`, `ADMIN_API_KEY`, `TELEGRAM_WEBHOOK_SECRET`, `SMS_WEBHOOK_TOKEN`, `WINNER_HASH_SALT`).
- Suppress verbose `httpx` / `httpcore` loggers (`WARNING`).

---

## 5. Database Schema & Concurrency Design

### Dialect Portability (`app/database/models.py`)

- `PK_INT = BigInteger().with_variant(Integer, "sqlite")` for autoincrementing surrogate PKs on both PostgreSQL (`BIGINT`) and SQLite (`INTEGER PRIMARY KEY AUTOINCREMENT`).
- All Telegram user/admin IDs stored as `BigInteger`.
- Money amounts stored in **integer minor units (santim)** (`ETB 50.00` = `5000`) to eliminate floating-point rounding bugs.

### Tables & Constraints

1. **`users`**
   - `id` (`PK_INT` PK), `telegram_user_id` (`BigInteger`, unique, not null, indexed), `username` (`String(64)`), `first_name` (`String(128)`), `last_name` (`String(128)`), `phone_number` (`String(32)`, indexed, nullable, E.164 `+251...`), `is_active` (`Boolean`, default `True`), `registered_at`, `updated_at`.
2. **`lotteries`**
   - `id` (`PK_INT` PK), `title` (`String(200)`), `prize_description` (`Text`), `prize_amount_minor` (`Integer`, default `0`), `ticket_price_minor` (`Integer`, default `0`), `currency` (`String(8)`, default `"ETB"`), `capacity` (`Integer`, default `25`), `tickets_assigned` (`Integer`, default `0`), `max_tickets_per_user` (`Integer`, nullable, default `1`), `auto_draw_on_full` (`Boolean`, default `True`), `status` (`String(20)`, indexed, default `"draft"`), `created_by_telegram_id` (`BigInteger`), `created_at`, `opened_at`, `closed_at`, `drawn_at`.
   - CheckConstraints: `capacity > 0`, `tickets_assigned >= 0`, `tickets_assigned <= capacity`, `ticket_price_minor >= 0`, `prize_amount_minor >= 0`, `max_tickets_per_user IS NULL OR max_tickets_per_user > 0`, `status IN ('draft', 'open', 'closed', 'drawn', 'cancelled')`.
3. **`lottery_orders`**
   - `id` (`PK_INT` PK), `order_code` (`String(32)`, unique, indexed), `lottery_id` (FK `lotteries.id`, `RESTRICT`), `user_id` (FK `users.id`, `RESTRICT`), `selected_numbers_json` (`Text`), `ticket_count` (`Integer`), `unit_amount_minor` (`Integer`), `total_amount_minor` (`Integer`), `currency` (`String(8)`, default `"ETB"`), `status` (`String(32)`, indexed, default `"pending"`), `payment_method` (`String(32)`, default `"telebirr_sms"`), `claimed_tx_ref` (`String(64)`, nullable, indexed), `verified_tx_ref` (`String(64)`, nullable), `screenshot_file_id` (`String(256)`, nullable), `screenshot_file_type` (`String(32)`, nullable), `screenshot_caption` (`Text`, nullable), `screenshot_submitted_at` (`DateTime(timezone=True)`, nullable), `confirmed_by` (`String(64)`, nullable), `reviewed_by_telegram_id` (`BigInteger`, nullable), `review_note` (`Text`, nullable), `reviewed_at` (`DateTime(timezone=True)`, nullable), `expires_at` (`DateTime(timezone=True)`, indexed), `created_at`, `confirmed_at`, `cancelled_at`.
   - CheckConstraints: `ticket_count > 0`, `unit_amount_minor >= 0`, `total_amount_minor >= 0`, `status IN ('pending', 'pending_admin_review', 'confirmed', 'cancelled', 'rejected', 'expired')`.
   - Composite index: `(lottery_id, user_id, status)`.
4. **`tickets`**
   - `id` (`PK_INT` PK), `lottery_id` (FK `lotteries.id`, `RESTRICT`), `user_id` (FK `users.id`, `RESTRICT`), `order_id` (FK `lottery_orders.id`, `SET NULL`, nullable), `ticket_number` (`Integer`), `status` (`String(20)`, default `"active"`), `issued_at`.
   - UniqueConstraint: `uq_ticket_lottery_number` on `(lottery_id, ticket_number)`.
   - CheckConstraints: `ticket_number > 0`, `status IN ('active', 'void')`.
   - Composite index: `(lottery_id, user_id)`.
5. **`sms_transactions`**
   - `id` (`PK_INT` PK), `tx_number` (`String(64)`, unique, not null, indexed), `sender` (`String(32)`), `sim` (`String(32)`, nullable), `receiver_name` (`String(128)`, nullable), `payer_name` (`String(128)`, nullable), `payer_masked_phone` (`String(32)`), `amount_minor` (`Integer`), `currency` (`String(8)`, default `"ETB"`), `sms_timestamp` (`DateTime(timezone=True)`), `sent_stamp_ms` (`BigInteger`, nullable), `received_stamp_ms` (`BigInteger`, nullable), `raw_text_hash` (`String(64)`), `status` (`String(32)`, indexed), `matched_order_id` (FK `lottery_orders.id`, `SET NULL`, nullable), `notes` (`Text`, nullable), `created_at`, `processed_at`.
   - CheckConstraints: `amount_minor > 0`, `status IN ('matched', 'unmatched', 'ambiguous', 'ignored_amount_mismatch', 'late_conflict_needs_review', 'manually_resolved')`.
6. **`draws`**
   - `id` (`PK_INT` PK), `lottery_id` (FK `lotteries.id`, `RESTRICT`, **unique=True**), `winning_ticket_id` (FK `tickets.id`, `RESTRICT`, **unique=True**), `winning_ticket_number` (`Integer`), `winner_user_id` (FK `users.id`, `RESTRICT`), `eligible_ticket_count` (`Integer > 0`), `frozen_entries_json` (`Text`), `entries_sha256` (`String(64)`), `algorithm_version` (`String(64)`, `"secrets.choice-v1-sha256-canonical-json"`), `announcement_sent` (`Boolean`, default `False`), `announcement_sent_at`, `drawn_at`.
7. **`audit_events`**
   - `id` (`PK_INT` PK), `event_type` (`String(64)`, indexed), `actor_telegram_id` (`BigInteger`, indexed, nullable), `actor_type` (`String(32)`), `lottery_id` (FK `lotteries.id`, `SET NULL`, nullable), `details_json` (`Text`), `created_at` (indexed).

### Connection & Locking (`app/database/connection.py`)

- **PostgreSQL:** `pool_pre_ping=True`, `pool_recycle=300`, row-level locking via `SELECT ... FOR UPDATE`.
- **SQLite:** `PRAGMA foreign_keys=ON`, `PRAGMA busy_timeout=5000`, `PRAGMA journal_mode=WAL` (file DBs), writes wrapped in `write_transaction(session)` using an `RLock` + `BEGIN IMMEDIATE` (when `not session.in_transaction()`).
- **`init_db()`:** Runs `Base.metadata.create_all(engine)` plus `_ensure_additive_columns(engine)` for safe incremental schema additions.

---

## 6. Service Layer & Business Rules

1. **Registration & Identity (`app/services/registration.py`):**
   - `register_or_update_user`: Identifies users strictly by numeric `telegram_user_id` (`IntegrityError` race-safe).
   - `update_user_phone`: Enforces `contact_user_id == telegram_user_id` (anti-spoofing), normalizes Ethiopian (`09...`/`07...` -> `+251...`) and international numbers to E.164.
   - `match_ethiopian_phone_mask`: Compares stored E.164 phone (`+251912344462`) against Telebirr masked strings (`2519****4462` or `2517****4462`) by core 9-digit prefix (`7`/`9`) + last 4 digits.
   - `format_winner_public_display`: Returns `@username` if set, otherwise `Participant #<8-char salted HMAC-SHA256>`.
2. **Lottery Management (`app/services/lottery.py`):**
   - `require_admin`: Checks `actor_telegram_id in settings.ADMIN_IDS`; writes `unauthorized_admin_attempt` via an independent session so it never commits caller work before raising `AuthorizationError`.
   - Lifecycle: `draft` -> `open` -> `closed` -> `drawn` (plus `cancelled`). Drawn lotteries are immutable.
   - Admin creation sets `capacity`, `ticket_price_minor`, `prize_amount_minor`, `title`, `prize_description`, `max_tickets_per_user`, and `auto_draw_on_full`.
3. **Unified Reservation Orders & Manual Review (`app/services/orders.py`):**
   - Requires verified `user.phone_number` before creating an order (`PhoneRequiredError`).
   - `create_order`: Locks `Lottery`, expires stale holds, checks `status == "open"`, enforces `max_tickets_per_user` (counting active tickets + active holds) and `MAX_PENDING_ORDERS_PER_USER`, locks exact price (`unit_amount_minor = lottery.ticket_price_minor`, `total_amount_minor = count * unit_amount_minor`), holds numbers `🟡` until `expires_at`. If `ticket_price_minor == 0`, confirms immediately.
   - `claim_order_tx_ref`: Two-Way Tx ID Fallback:
     - Checks `tx_ref` isn't already claimed by another active/confirmed order or already matched in `sms_transactions`.
     - If an `unmatched`/`ambiguous` `SmsTransaction` with `tx_number == tx_ref` and **exact** `amount_minor == order.total_amount_minor` already exists -> confirms the order immediately!
     - Otherwise saves `order.claimed_tx_ref = tx_ref` for instant auto-confirmation when the SMS webhook arrives.
   - `submit_order_screenshot`: Transitions order to `pending_admin_review` and extends `expires_at` (`ADMIN_REVIEW_EXPIRY_MINUTES`), keeping numbers protected while admins review.
   - `confirm_order_locked`: Inside `Lottery` lock, transitions `order.status = "confirmed"` **before** issuing tickets (preventing self-collision), issues all tickets via `tickets.py`, and invokes `close_and_maybe_draw_if_full()`.
   - `approve_order_manually` / `reject_order_manually` / `cancel_order`: Atomic admin review & user cancellation.
4. **Concurrency-Safe Ticket Issuance (`app/services/tickets.py`):**
   - `issue_ticket_in_transaction`: Under locked `Lottery`, checks `status == "open"`, `tickets_assigned + active_reserved + 1 <= capacity`, executes guarded atomic `UPDATE lotteries SET tickets_assigned = tickets_assigned + 1 WHERE id = :id AND status = 'open' AND tickets_assigned < capacity`, inserts `Ticket`, and records `ticket_issued`.
5. **Telebirr SMS Webhook Processing (`app/services/sms.py`):**
   - Validates `from` against `ALLOWED_SMS_SENDERS` (drops unknown senders immediately with `200 OK` without storing text) and optional `sim` against `ALLOWED_SMS_SIMS`.
   - Parses Telebirr credit SMS (`You have received ETB <amount> from <payer>(<masked_phone>) on <DD/MM/YYYY HH:MM:SS>. Your transaction number is <tx_number>.`), handling multi-line text, extra spaces, commas (`1,000.00`), and optional `Dear <receiver_name>` check (`TELEBIRR_EXPECTED_RECEIVER_NAME`). Non-credit `127` SMS messages return `200 OK` (`ignored_non_credit`).
   - Idempotent deduplication by `tx_number` in `sms_transactions` (duplicate hits immediately return `200 OK`, `duplicate: true`).
   - Matching order under lock (strictly **exact amount** `sms.amount_minor == order.total_amount_minor`):
     1. Active `pending` / `pending_admin_review` order with `claimed_tx_ref == tx_number`.
     2. Unique active `pending` / `pending_admin_review` order where `user.phone_number` matches `payer_masked_phone` and `order.created_at - 2m <= sms_time`.
     3. **Option A Late Reclaim:** Most recent `expired` order (within `LATE_PAYMENT_RECLAIM_MINUTES`) matching `claimed_tx_ref` or unique `payer_masked_phone`, **only if** `lottery.status == "open"`, all selected numbers are still `🟢`, and user limits still pass; if taken/closed -> records `late_conflict_needs_review` and triggers admin + buyer notifications.
     4. If `>1` active orders match `(masked_phone + exact_amount)` -> records `ambiguous` and notifies admins (never guesses).
     5. Otherwise -> records `unmatched` (ready for Two-Way Tx ID claim or manual admin resolution).
6. **Cryptographically Secure Exactly-Once Draw (`app/services/draw.py`):**
   - `close_and_maybe_draw_if_full`: Transitions `status = "closed"` when `tickets_assigned >= capacity`. If `auto_draw_on_full` is `True`, executes `execute_draw_locked` in the **same transaction**.
   - `execute_draw_locked`: Sorts active tickets by `(id, ticket_number)`, builds canonical compact JSON, hashes with SHA-256, selects winner via `secrets.choice`, inserts `Draw`, sets `lottery.status = "drawn"`, and logs `draw_completed`.
   - Post-commit notifications (`app/services/notifications.py`): Sends buyer confirmation DMs, private admin payout details (with winner phone/username), winner DM, and privacy-safe channel announcement strictly **after** DB commit, then sets `announcement_sent = True`.

---

## 7. Telegram Bot UX & Handlers (`app/bot/`)

### User Commands & Persistent Menu

- **Commands:** `/start`, `/register`, `/phone`, `/profile`, `/help`, `/lottery`, `/pick`, `/mytickets`, `/cancel`.
- **Persistent `ReplyKeyboardMarkup`:** `Register`, `View Lottery`, `Pick Numbers`, `My Tickets`, `Help` (plus one-time `phone_share_keyboard()` with `request_contact=True`).
- **Phone Gate:** Any unverified user attempting `/lottery`, `/pick`, `View Lottery`, `Pick Numbers`, or number callbacks is prompted to share their contact first. Once verified, the bot immediately sends the 5×5 number grid.

### Inline Callback Contracts (<= 64 bytes)

- `pick:<lottery_id>:<num>:<page>` — Select 1 number and create `LotteryOrder`
- `taken:<lottery_id>:<num>:<page>` / `reserved:<lottery_id>:<num>:<page>` — Alert explaining unavailability
- `multi:<lottery_id>:<page>` / `multipage:<lottery_id>:<page>` — Toggle multi-select mode
- `toggle:<lottery_id>:<num>:<page>` / `clear_cart:<lottery_id>:<page>` — Update `context.user_data["carts"]`
- `create_order:<lottery_id>:<page>` — Create multi-number `LotteryOrder`
- `enter_tx:<order_id>` — Prompt user to enter Telebirr Tx ID (`DL241J0ZDQ`)
- `upload_proof:<order_id>` — Prompt user to upload payment screenshot
- `cancel_order:<order_id>` — Cancel unpaid order
- `pay_approve:<order_id>` / `pay_reject:<order_id>` — Admin manual approval/rejection callbacks
- `status:<lottery_id>:<page>` / `page:<lottery_id>:<page>` — Refresh / paginate grid

### Admin Bot Commands (Guarded by `ADMIN_IDS`)

- `/admin_help`, `/admin_list`, `/admin_payments`, `/admin_sms`
- `/admin_create <capacity> | <ticket_price_etb> | <winning_prize_etb> | <title> [| <prize_description>] [| <max_per_user>] [| auto|manual]`
- `/admin_open <id>`, `/admin_close <id>`, `/admin_draw <id>`, `/admin_inspect <id>`
- `/admin_approve <order_id>`, `/admin_reject <order_id> [reason]`

---

## 8. FastAPI Endpoints (`app/api/routes.py`)

- **Public:**
  - `GET /health` — Runs `SELECT 1`; returns `200` (`status: "ok"`, `database: "connected"`, `bot_mode`) or `503`.
  - `GET /lotteries`, `GET /lotteries/active`, `GET /lotteries/{lottery_id}` — Privacy-safe boards & draw proofs.
- **Admin** (guarded by `X-Admin-API-Key` using `secrets.compare_digest`; `503` if unconfigured, `403` if invalid):
  - `POST /admin/lotteries` (`201`)
  - `POST /admin/lotteries/{lottery_id}/open`
  - `POST /admin/lotteries/{lottery_id}/close`
  - `POST /admin/lotteries/{lottery_id}/draw` (`409` if already drawn)
  - `GET /admin/lotteries/{lottery_id}/audit`
  - `GET /admin/sms-transactions`
  - `POST /admin/orders/{order_id}/approve` / `POST /admin/orders/{order_id}/reject`
- **Webhooks:**
  - `POST /telegram/webhook` — Verifies `X-Telegram-Bot-Api-Secret-Token` (`compare_digest`).
  - `POST /webhooks/sms` and `POST /webhooks/sms/{token}` — Single SMS webhook handler; **zero HTTP headers required**; checks optional `SMS_WEBHOOK_TOKEN` (from path `{token}` or `?token=...` using `compare_digest` when configured); accepts `SmsForwarderPayload` (`from`, `text`, `sentStamp`, `receivedStamp`, `sim`); processes Telebirr credit SMS atomically and sends Telegram notifications post-commit.

---

## 9. Entrypoint & Deployment (`app/main.py`)

- **Lifespan:** Initializes DB (`init_db` + optional `ensure_demo_lottery`), creates an outbound `telegram.Bot` client when `TELEGRAM_BOT_TOKEN` is set (so `/webhooks/sms` can notify buyers/admins/channels in any mode), and runs `python-telegram-bot` in `polling` or `webhook` mode when enabled.
- **Standalone Worker:** `python -m app.main --bot-only` runs polling without FastAPI.
- **Production Setup (Free Tier Friendly):**
  - **Database:** Neon Free Serverless PostgreSQL (`pool_pre_ping=True`, `pool_recycle=300`).
  - **Web Service:** Render Web Service (`BOT_MODE=webhook`, `/health` check, `SMS_WEBHOOK_TOKEN` set in URL).

---

## 10. Verification & Test Suite (`pytest`)

- `tests/test_registration.py`: Telegram ID registration, contact-card anti-spoofing, E.164 normalization, Ethiopian phone mask matching, salted winner anonymization.
- `tests/test_lottery_and_tickets.py`: Lottery pricing/prize creation, `ADMIN_IDS` enforcement + `unauthorized_admin_attempt` logging, per-user limits, number collisions.
- `tests/test_draw_and_concurrency.py`: Auto-close + SHA-256 proof, exactly-once draw, 10-thread SQLite concurrent issuance & same-number contention (`ThreadPoolExecutor`), optional PostgreSQL concurrency test (`TEST_POSTGRES_URL`).
- `tests/test_orders_and_manual_review.py`: Phone gate, single/multi-number reservation hold/expiry/cancel, anti-hoarding limits, screenshot extended hold, admin approve/reject, no self-collision on confirmation.
- `tests/test_sms_webhook.py`: Headerless forwarder JSON payloads (`13-digit` ms timestamps, Unicode non-Telebirr sender filtering, non-credit `127` SMS ignored), Telebirr parser (comma amounts, whitespace, optional `Dear <name>`), URL token check, exact-amount enforcement, idempotent duplicate `tx_number`, phone-mask collision handling, Two-Way Tx ID fallback (SMS-first and Claim-first), Option A late auto-reclaim and late-conflict review.
- `tests/test_api.py`: `/health`, `/lotteries/*`, `/admin/*`, `/webhooks/sms[/{token}]`.
- `tests/test_bot_handlers.py`: Async Telegram handler tests for phone gate, `/start`, `/pick`, 5×5 grid, multi-select orders, Tx ID entry, screenshot approval/rejection, channel announcements without PII leaks, admin payout notifications, and admin command auth.
