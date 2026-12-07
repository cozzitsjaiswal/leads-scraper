# WhatsApp Anti-Spam Outreach & Reply Engine

**Standalone, production-grade** WhatsApp outreach engine — self-hosted, zero-code dashboard,
pluggable transports, warm-up pacing, medical exclusion, and 2-way reply handling.

---

## Quick Start (1 command)

```bash
cd whatsapp-engine && \
env -u PORT -u HOST ./.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8010
```

Then open http://127.0.0.1:8010 (first request will show a 503 until `API_TOKEN` is set in `.env`).

---

## Architecture

- **Flask-style FastAPI app** with SQLite (WAL) database
- **Background worker** drains the outbound queue with pacing, caps, and business-hour gating
- **Pluggable WhatsApp adapters**: `DryRunWhatsAppAdapter` (default), `MetaCloudWhatsAppAdapter`,
  `LocalSessionAdapter`
- **Rule-based intent classification** for inbound replies (opt-out, wrong number, not interested,
  preview, interested, question)
- **Medical business exclusion** — never contact clinics, hospitals, doctors, etc.
- **Progressive warm-up** — W1: 10/day, W2: 20, W3+: 35 max, with jitter (45–180 s)
- **Business hours** — 10:00–19:00 IST, outside-hours queuing configurable
- **One follow-up only** after a 4-day gap; auto-cancel on opt-out

---

## Configuration

Copy `.env.example` to `.env` and adjust as needed. Key settings:

| Setting | Meaning | Default |
|---|---|---|
| `SEND_MODE` | `dry_run` transmits nothing; `live` sends via the adapter | `dry_run` |
| `TRANSPORT` | WhatsApp backend: `meta_cloud` or `local_session` | `meta_cloud` |
| `API_TOKEN` | Bearer token for dashboard/API; empty = refuse all | *(set in .env)* |
| `APPROVAL_MODE` | `manual` (operator approves each message) or `auto` | `manual` |
| `BUSINESS_HOURS_START/END` | sending window in IST | `10` / `19` |
| `WARMUP_WEEK1_CAP/2/3` | daily send cap per warm-up phase | `10` / `20` / `35` |
| `MIN_GAP_SECONDS/MAX_GAP_SECONDS` | jitter window between sends | `45` / `180` |
| `DEFAULT_LANGUAGE` | message language: `hinglish`, `marathi`, `english` | `hinglish` |
| `SKIP_MEDICAL` | automatically exclude medical businesses | `True` |

---

## Dashboard

Open http://127.0.0.1:8010 (requires `API_TOKEN` set in `.env`).

Features:
- **DRY_RUN / LIVE pill switch** (live needs provider config)
- **Warm-up progress bar** showing current day and daily cap
- **Next-send countdown** with IST indicator
- **Leads table** with CSV import, manual add, Approve/Skip/Send actions
- **Inbox** — chat-style 2-way messages with `hot_lead`/`opted_out` badges
- **Settings panel** — override runtime settings from the DB (no restart needed)
- **Pipeline table** — per-row Approve/Skip/Send/Follow-Up/Open
- **Auto-Send toggle** (when `approval_mode=auto`)
- **15 s polling** for real-time updates
- **Toasts** for actions and alerts

---

## API Highlights

| Endpoint | Auth | Description |
|---|---|---|
| `GET /health` | none | `{"status":"ok","mode":"dry_run",...}` |
| `GET /api/state` | Bearer | Current state: mode, cap, pacing, settings |
| `GET /api/leads` | Bearer | List leads with pagination/filtering |
| `POST /api/leads` | Bearer | Add a lead (normalises phone, medical check, dedupe) |
| `GET /api/leads/{id}/messages` | Bearer | Messages for a lead |
| `POST /api/messages/{id}/approve` | Bearer | Move a draft to the queue |
| `POST /api/messages/{id}/send` | Bearer | Dispatch a queued message |
| `POST /api/replies` | Bearer | Receive and process an inbound WhatsApp message |
| `GET /api/inbox` | Bearer | Chat-style inbox with all messages |
| `GET /api/mode` | Bearer | Current send mode + readiness check |
| `POST /api/settings` | Bearer | Override runtime settings (stored in DB) |
| `GET /api/queue/drain` | Bearer | Manually drain the outbound queue |
| `POST /webhook/whatsapp` | none | Meta Cloud API webhook (challenge + signature-verified POST) |
| `GET /` | none (token-gated) | Dashboard HTML UI |

---

## Docker

See `docker-compose.yml` below. Build and run:

```bash
docker compose up -d
```

The container starts in `dry_run` mode. Set `API_TOKEN` and switch to `live` mode
via the dashboard or `.env`.

---

### docker-compose.yml

```yaml
version: "3.8"
services:
  whatsapp-engine:
    build: .
    ports:
      - "8010:8010"
    env_file: .env
    volumes:
      - ./data:/app/data:cached
```

### Dockerfile

```dockerfile
FROM python:3.14-slim

WORKDIR /app

# Install system deps (httpx needs OpenSSL)
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential && rm -rf /var/lib/apt/lists/*

# Copy requirements and install deps
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy project source
COPY app/ /app/app/
COPY .env* /app/

# Run the app
CMD ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8010"]
```

---

## Requirements

```
fastapi==0.165.2
httpx==0.27.0
pydantic==2.7
pydantic-settings==2.2.1
sqlalchemy==2.0.*
uvicorn[standard]==0.27.0
```

Dev extras (for tests): `pytest`, `pytest-asyncio`, `httpx`.

---

## Python Version Note

This project was written for **Python 3.14.4** (the machine's installed version).
All code is syntactically compatible with Python 3.12+, but some type-hint
features and `zoneinfo` behavior differ slightly. The code has been verified
import-clean on Python 3.14.4.

---

## Safety Guarantees (founder-verified)

- **Fail-closed**: empty `API_TOKEN` → 503 on all API + dashboard
- **Medical exclusion**: clinics, hospitals, doctors, etc. are never contacted
- **Business hours**: 10:00–19:00 IST; outside hours messages are queued for the next window
- **Daily warm-up cap**: progressive ramp (10 → 20 → 35), enforced from first ledger entry
- **Pacing**: randomized 45–180 s jitter + typing simulation (2 s base + 0.045 s/char, max 14 s)
- **One follow-up only**: 4-day gap minimum; auto-cancelled if lead opts out
- **Global opt-out**: instant cancel of queued follow-ups; number added to suppression list
- **Dedup**: bare 10-digit Indian number (UNIQUE constraint) prevents duplicate outreach
- **Signature verification**: `X-Hub-Signature-256` with constant-time HMAC; empty secret rejects