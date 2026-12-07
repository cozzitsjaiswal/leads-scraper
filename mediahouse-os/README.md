# Media House OS

A self-hosted, open-source agency platform for **Media House** (owner: Shubham Jaiswal, Pune).
You run the whole agency by chatting in Hinglish or English: find leads, email them,
call the ones who don't reply, and build them a free website preview — all from one
Command Center on your own machine.

There is no paid or rented SaaS in the system. No Apify, no Vapi, no Retell, no
MailerLite, no Zapier, no Make. Everything runs in one Python process on one Ubuntu box
(or a free cloud VM) and talks to the internet with open-source libraries only.

---

## One-command launch

```bash
cd mediahouse-os && ./start.sh
```

Then open **http://127.0.0.1:8000**.

`start.sh` creates `.venv`, installs `requirements.txt`, copies `.env.example` to `.env`
if needed, creates `data/previews/`, and starts uvicorn.

Options:

```bash
PORT=9000 ./start.sh                       # different port
HOST=0.0.0.0 ./start.sh                    # listen on the LAN
PYTHON_BIN=python3.12 ./start.sh           # pick the interpreter
```

Docker alternative (data survives in a named volume):

```bash
cp .env.example .env && docker compose up -d
```

---

## What it does

Type this into the command bar at `/`:

> Pune ke 50 interior designers nikalo, unhe personalized email bhejo, aur jo reply na karein unhe AI call lagao

and the commander turns it into an ordered job graph:

```
scrape -> enrich -> email_campaign -> call_campaign(only_non_responders=true)
```

Every job is a row in the `jobs` table, run by an async worker pool with retries and
exponential backoff, and pushed live to the dashboard over SSE (`/api/events/stream`).

### The six modules

| # | Module | What it does |
|---|--------|--------------|
| 1 | **Lead hunter** | Google Maps, Justdial / IndiaMART / Yellow Pages, Instagram, website crawl and OSM. Dedupes by phone → email → domain → name+city. Medical businesses are permanently excluded. Every lead gets a deterministic 0–100 score. |
| 2 | **CRM + queue** | SQLite (`leads`, `outreach_emails`, `call_logs`, `generated_sites`, `jobs`, `opt_outs`), PostgreSQL-ready via SQLAlchemy. Persistent queue, priorities, retries, live events. |
| 3 | **Email engine** | Your own mailbox over SMTP + IMAP. MX verification, Hinglish personalisation per website gap, a 3-step drip (day 3, day 7) that pauses on reply or opt-out, daily and per-domain caps. |
| 4 | **AI calling** | Human-like Hinglish / English / Marathi state machine with barge-in and objection handling (`busy`, `kal call karo`, `mehnga hai`, `already hai website`, …). "Call mat karo" ends the call and suppresses the number instantly. Transcript and outcome are saved. |
| 5 | **Website factory** | One self-contained HTML preview per client at `/previews/<slug>/`, with an EN/हिं/मरा language switcher and a 1-tap WhatsApp booking button pointing at **+91 8208271038**. No build step, no external assets. |
| 6 | **Command Center** | The single-page dashboard at `/`: command bar, live pipeline board, call transcript view, browser test-call mode, Settings panel. |

---

## Safety and compliance

These are enforced in one place (`app/safety.py`), and every outbound path calls
`assert_can_email` / `assert_can_call` before it does anything:

- **DRY_RUN by default.** `DRY_RUN_EMAIL=true` and `DRY_RUN_CALLS=true`. Messages are
  composed and recorded, nothing is transmitted. Flip a switch in Settings (or `.env`)
  when you have tested and are ready.
- **Do-Not-Call always wins.** A DNC utterance ends the call immediately, writes an
  `opt_outs` row and sets the lead's `do_not_call` flag. Email opt-out blocks email only;
  phone DNC blocks calls only; channel `all` blocks both.
- **No medical scraping.** Clinics, doctors, hospitals, dentists, pharma and similar are
  rejected at intake and blocked again at send/call time.
- **Caps.** Daily send cap, per-domain cap and a minimum gap between messages.
- **Auditable.** Every blocked attempt is recorded on the `outreach_emails` row as
  `skipped` with the reason (`opted_out`, `medical_excluded`, `daily_cap`, …).

## Zero-cost by default

| Piece | Default | Free alternatives |
|-------|---------|-------------------|
| LLM | `LLM_PROVIDER=offline` (deterministic templates, no network) | `ollama` (local), `gemini` free tier, `groq` free tier |
| STT | `browser` (Web Speech API in the dashboard) | `whisper` (`pip install openai-whisper`), `deepgram` |
| TTS | `browser` (`speechSynthesis`) | `edge-tts`, `piper` (fully local) |
| Calls | `VOICE_MODE=browser` (test calls in the dashboard) | SIP dialer built, **not connected yet** (see below) |
| Email | your own SMTP mailbox | any SMTP provider you control |
| Hosting | this machine / free VM | Caddy or Nginx sample in `deploy/` |

Nothing needs an API key to boot. The platform never stops working because a key expired.

---

## Turning things on

1. **Email.** Fill `SMTP_*` and `IMAP_*` in `.env` (Gmail needs an App Password). Set
   `DRY_RUN_EMAIL=false` only after a test send to your own address.
2. **Calls.** Browser test mode works today and needs no trunk. **Live calling is not
   connected yet:** the SIP dialer and its `pjsua` command exist, but no code path places
   a real call, so the Settings panel refuses `VOICE_MODE=sip` rather than accept a mode
   that does nothing. Configuring `SIP_TRUNK_HOST/_USER/_PASSWORD/_CALLER_ID` prepares the
   dial plan but does not enable outbound calls.
3. **Better copy.** Set `LLM_PROVIDER=ollama` with a local model, or a free Gemini/Groq key.
4. **Public access.** Put Caddy or Nginx in front — see `deploy/Caddyfile` and
   `deploy/nginx.conf`. Both keep `/api/events/stream` unbuffered so the dashboard stays live.

---

## Tests

```bash
cd mediahouse-os && ./.venv/bin/python -m pytest -q
```

88 tests cover the scrapers, safety gates, email engine (composition, transport injection,
drip timing, bounce/failure recording), the voice state machine and call persistence, the
site factory, the commander, the job queue (priority, retries, backoff, drain) and the whole
HTTP surface through `TestClient`. Tests use a temporary SQLite database and never touch
the network or your real data.

---

## Layout

```
mediahouse-os/
├── app/
│   ├── main.py              # FastAPI app: API, SSE, dashboard, /previews
│   ├── api.py               # REST surface for the Command Center
│   ├── config.py            # settings (env + Settings panel)
│   ├── db.py                # engine/session, SQLite WAL, PostgreSQL-ready
│   ├── models.py            # the six tables + UTCDateTime
│   ├── safety.py            # every compliance gate lives here
│   ├── scrapers/            # google_maps, directories, instagram, website, osm
│   ├── services/            # crm, queue, emailer, inbox, handlers, site_factory,
│   │                        # scoring, llm, commander
│   ├── voice/               # intents, state_machine, providers, telephony, session
│   └── templates/dashboard.html
├── tests/
├── deploy/                  # Caddyfile, nginx.conf
├── start.sh
├── Dockerfile
├── docker-compose.yml
└── .env.example
```

### API sketch

```
GET  /api/health                      counts, status
GET  /api/leads?city=&category=        filtered list
POST /api/leads                       manual lead intake (medical rejected)
GET  /api/leads/{id}                  lead + emails + calls + sites
POST /api/leads/{id}/opt-out?channel=  suppress (email | call | all)
POST /api/leads/{id}/score            re-score
POST /api/leads/{id}/verify-email     MX check
POST /api/command                     parse + enqueue the pipeline
POST /api/command/preview             parse only
GET  /api/jobs?status=                queue board
POST /api/jobs/{id}/cancel            cancel a pending job
POST /api/campaigns/email|call        enqueue a campaign
GET  /api/campaigns/stats             funnel counts
POST /api/calls/start|turn|hangup     browser test call
GET  /api/calls                       call logs + transcripts
GET  /api/voice/status                which STT/TTS/telephony are usable
GET  /api/sites  POST /api/sites/lead/{id}
GET  /api/settings  POST /api/settings
GET  /api/events/stream               SSE
```

---

## Notes and honest limits

- **Scraping.** Parsers are pure functions over HTML/JSON and work offline. Live fetching
  honours `ENABLE_LIVE_SCRAPING` and a polite delay. Google Maps, Justdial and Instagram
  may rate-limit or block a datacenter IP; OSM is the always-available fallback.
- **Calls.** Browser mode uses the Web Speech API, so it depends on the browser. Real
  outbound calls need a SIP trunk you own, and the wiring that would place them is not
  finished, so the panel offers browser mode only. The platform has no hosted telephony.
- **One owner.** There is no login: the app is meant to run on your machine or a private
  VM behind Caddy/Nginx. Don't expose port 8000 to the open internet unproxied.
