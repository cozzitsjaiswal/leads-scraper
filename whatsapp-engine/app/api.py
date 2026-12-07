"""HTTP surface: dashboard, JSON API and the Meta webhook.

Authentication is a single operator bearer token. It fails *closed*: if
``API_TOKEN`` is empty the API refuses to serve instead of opening up, because
an unauthenticated endpoint here can send WhatsApp messages from the founder's
own number.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
from datetime import datetime, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import get_settings
from .db import get_session_factory, init_db, session_scope
from .models import Lead, LeadStatus, Message, MessageDirection, MessageStatus, Setting
from .safety import (
    check_can_send,
    display_phone,
    instance_age_days,
    is_within_business_hours,
    next_business_window_start,
    now_local,
    pacing_delay,
    sends_today,
    tzinfo,
)
from .service import (
    add_lead,
    approve_message,
    create_draft,
    dispatch,
    draft_all_new,
    edit_draft,
    ingest_csv,
    skip_message,
)
from .transports import transport_status, verify_signature

log = logging.getLogger("wa.api")

TEMPLATE_DIR = Path(__file__).resolve().parent / "templates"

app = FastAPI(title="Media House WhatsApp Engine", version="1.0.0", docs_url=None, redoc_url=None)


# --- Auth --------------------------------------------------------------------


def _provided_token(request: Request) -> str:
    header = request.headers.get("authorization") or ""
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return (request.cookies.get("wa_token") or "").strip()


def _token_ok(request: Request) -> bool:
    settings = get_settings()
    if not settings.api_token:
        return False
    provided = _provided_token(request)
    if not provided:
        return False
    return hmac.compare_digest(provided, settings.api_token)


def require_token(request: Request) -> None:
    settings = get_settings()
    if not settings.api_token:
        raise HTTPException(
            status_code=503,
            detail="API_TOKEN is not set. Generate one, put it in .env, and restart.",
        )
    if not _token_ok(request):
        raise HTTPException(status_code=401, detail="Invalid or missing token")


def db_session():
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()


# --- Serialisation ----------------------------------------------------------


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def message_dict(message: Message) -> dict:
    return {
        "id": message.id,
        "lead_id": message.lead_id,
        "direction": message.direction,
        "body": message.body,
        "status": message.status,
        "intent": message.intent,
        "is_follow_up": bool(message.is_follow_up),
        "error": message.error,
        "scheduled_for": _iso(message.scheduled_for),
        "sent_at": _iso(message.sent_at),
        "created_at": _iso(message.created_at),
    }


def lead_dict(lead: Lead, *, last_message: Message | None = None) -> dict:
    return {
        "id": lead.id,
        "phone": display_phone(lead.phone),
        "phone_raw": lead.phone,
        "business_name": lead.business_name,
        "contact_name": lead.contact_name,
        "city": lead.city,
        "category": lead.category,
        "language": lead.language,
        "status": lead.status,
        "opted_out": bool(lead.opted_out),
        "needs_founder": bool(lead.needs_founder),
        "follow_ups_sent": lead.follow_ups_sent,
        "last_sent_at": _iso(lead.last_sent_at),
        "preview_url": lead.preview_url,
        "last_message": message_dict(last_message) if last_message else None,
    }


def _last_messages(db: Session) -> dict[int, Message]:
    rows = db.execute(
        select(Message).order_by(Message.lead_id, Message.created_at.desc(), Message.id.desc())
    ).scalars().all()
    latest: dict[int, Message] = {}
    for message in rows:
        latest.setdefault(message.lead_id, message)
    return latest


# --- Health -----------------------------------------------------------------


@app.get("/health")
def health() -> dict:
    """Unauthenticated on purpose: it exposes no data and enables monitoring."""
    settings = get_settings()
    return {
        "status": "ok",
        "mode": settings.send_mode,
        "transport": settings.transport,
        "auth_configured": bool(settings.api_token),
        "time": _iso(datetime.now(timezone.utc)),
    }


# --- State ------------------------------------------------------------------


def state_payload(db: Session) -> dict:
    settings = get_settings()
    approval = settings.approval_mode
    stored = db.get(Setting, "approval_mode")
    if stored is not None and stored.value in ("manual", "auto"):
        approval = stored.value

    age = instance_age_days(db)
    cap = today_cap(db)
    used = sends_today(db)

    return {
        "mode": settings.send_mode,
        "transport": transport_status(),
        "approval_mode": approval,
        "warmup": {
            "day": age,
            "cap": cap,
            "used": used,
            "remaining": max(0, cap - used),
            "pct": round(min(100.0, 100.0 * used / cap), 1) if cap else 0.0,
            "ramp_days": settings.warmup_ramp_days,
        },
        "hours": {
            "start": settings.business_hours_start,
            "end": settings.business_hours_end,
            "timezone": settings.business_timezone,
            "open": is_within_business_hours(),
            "local_time": now_local().strftime("%Y-%m-%d %H:%M"),
            "next_open": _iso(next_business_window_start()),
        },
        "pacing": {
            "next_send_in": round(pacing_delay(db), 1),
            "min_gap": settings.min_gap_seconds,
            "max_gap": settings.max_gap_seconds,
        },
        "founder": {
            "name": settings.founder_name,
            "whatsapp": display_phone(settings.founder_whatsapp),
        },
    }


@app.get("/api/state", dependencies=[Depends(require_token)])
def get_state(db: Session = Depends(db_session)) -> dict:
    return state_payload(db)


# --- Leads ------------------------------------------------------------------


class LeadIn(BaseModel):
    phone: str
    business_name: str = ""
    contact_name: str = ""
    city: str = ""
    category: str = ""
    website_url: str = ""
    observation_gap: str = ""
    preview_url: str = ""
    language: str = ""


class BodyIn(BaseModel):
    body: str = Field(default="", max_length=4000)


class ReplyIn(BaseModel):
    phone: str
    body: str = Field(min_length=1, max_length=4000)


class ModeIn(BaseModel):
    mode: str
    confirm: bool = False


class SettingsIn(BaseModel):
    approval_mode: str | None = None
    default_language: str | None = None
    business_hours_start: int | None = None
    business_hours_end: int | None = None


@app.get("/api/leads", dependencies=[Depends(require_token)])
def list_leads(
    status: str = "", db: Session = Depends(db_session)
) -> dict:
    query = select(Lead).order_by(Lead.updated_at.desc(), Lead.id.desc())
    if status:
        query = query.where(Lead.status == status)
    leads = db.execute(query).scalars().all()
    latest = _last_messages(db)
    return {"leads": [lead_dict(lead, last_message=latest.get(lead.id)) for lead in leads]}


@app.post("/api/leads", dependencies=[Depends(require_token)])
async def create_lead(payload: LeadIn, db: Session = Depends(db_session)) -> dict:
    lead, reason = add_lead(db, **payload.model_dump())
    if lead is None:
        code = {
            "duplicate": 409,
            "invalid_phone": 422,
            "medical_excluded": 422,
            "suppressed": 409,
        }.get(reason, 400)
        detail = {
            "duplicate": "That number is already in the list",
            "invalid_phone": "Not a valid Indian mobile number",
            "medical_excluded": "Medical businesses are excluded",
            "suppressed": "That number opted out or is blacklisted",
        }.get(reason, reason)
        raise HTTPException(status_code=code, detail=detail)
    message = await create_draft(db, lead)
    db.commit()
    return {"lead": lead_dict(lead), "draft": message_dict(message) if message else None}


@app.post("/api/leads/import", dependencies=[Depends(require_token)])
async def import_leads(
    file: UploadFile = File(...), db: Session = Depends(db_session)
) -> dict:
    raw = await file.read()
    if len(raw) > 2_000_000:
        raise HTTPException(status_code=413, detail="CSV too large (2 MB limit)")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = raw.decode("latin-1")
        except UnicodeDecodeError:
            raise HTTPException(status_code=415, detail="CSV must be UTF-8 text") from None
    result = ingest_csv(db, text)
    db.commit()
    return result.as_dict()


@app.post("/api/leads/draft-all", dependencies=[Depends(require_token)])
async def draft_all(db: Session = Depends(db_session)) -> dict:
    count = await draft_all_new(db)
    db.commit()
    return {"drafted": count}


# --- Messages ---------------------------------------------------------------


@app.get("/api/leads/{lead_id}/messages", dependencies=[Depends(require_token)])
def lead_messages(lead_id: int, db: Session = Depends(db_session)) -> dict:
    lead = db.get(Lead, lead_id)
    if lead is None:
        raise HTTPException(status_code=404, detail="Lead not found")
    rows = db.execute(
        select(Message).where(Message.lead_id == lead_id).order_by(Message.created_at, Message.id)
    ).scalars().all()
    return {"lead": lead_dict(lead), "messages": [message_dict(m) for m in rows]}


@app.post("/api/messages/{message_id}/approve", dependencies=[Depends(require_token)])
def api_approve(message_id: int, db: Session = Depends(db_session)) -> dict:
    message = db.get(Message, message_id)
    if message is None:
        raise HTTPException(status_code=404, detail="Message not found")
    try:
        approve_message(db, message)
    except Exception as exc:  # Blocked
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    db.commit()
    return {"message": message_dict(message)}


@app.post("/api/messages/{message_id}/skip", dependencies=[Depends(require_token)])
def api_skip(message_id: int, db: Session = Depends(db_session)) -> dict:
    message = db.get(Message, message_id)
    if message is None:
        raise HTTPException(status_code=404, detail="Message not found")
    skip_message(db, message)
    db.commit()
    return {"message": message_dict(message)}


@app.post("/api/messages/{message_id}/edit", dependencies=[Depends(require_token)])
def api_edit(message_id: int, payload: BodyIn, db: Session = Depends(db_session)) -> dict:
    message = db.get(Message, message_id)
    if message is None:
        raise HTTPException(status_code=404, detail="Message not found")
    try:
        edit_draft(db, message, payload.body)
    except Exception as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    db.commit()
    return {"message": message_dict(message)}


@app.post("/api/messages/{message_id}/send", dependencies=[Depends(require_token)])
async def api_send(
    message_id: int, db: Session = Depends(db_session)
) -> dict:
    message = db.get(Message, message_id)
    if message is None:
        raise HTTPException(status_code=404, detail="Message not found")
    if message.direction != MessageDirection.OUTBOUND.value:
        raise HTTPException(status_code=409, detail="Only outbound messages can be sent")
    if message.status in (MessageStatus.DRAFT.value,):
        try:
            approve_message(db, message)
        except Exception as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        db.commit()
    result = await dispatch(db, message)
    return {
        "sent": result.sent,
        "reason": result.reason,
        "detail": result.detail,
        "simulated": result.simulated,
        "scheduled_for": _iso(result.scheduled_for),
        "message": message_dict(message),
    }


@app.post("/api/queue/drain", dependencies=[Depends(require_token)])
async def api_drain(db: Session = Depends(db_session)) -> dict:
    from .service import drain_queue

    summary = await drain_queue(db)
    return summary


@app.post("/api/leads/{lead_id}/follow-up", dependencies=[Depends(require_token)])
async def api_follow_up(lead_id: int, db: Session = Depends(db_session)) -> dict:
    from .safety import follow_up_due

    lead = db.get(Lead, lead_id)
    if lead is None:
        raise HTTPException(status_code=404, detail="Lead not found")
    if lead.opted_out:
        raise HTTPException(status_code=409, detail="Lead opted out")
    if not follow_up_due(db, lead):
        settings = get_settings()
        raise HTTPException(
            status_code=409,
            detail=f"Follow-up not allowed yet (needs {settings.follow_up_min_gap_days} days "
                   f"since the last message, max {settings.max_follow_ups})",
        )
    message = await create_draft(db, lead, is_follow_up=True)
    db.commit()
    return {"draft": message_dict(message) if message else None}


# --- Inbox / replies --------------------------------------------------------


@app.get("/api/inbox", dependencies=[Depends(require_token)])
def inbox(db: Session = Depends(db_session)) -> dict:
    """Chat-style conversation list: one row per lead, newest activity first."""
    leads = db.execute(select(Lead)).scalars().all()
    latest = _last_messages(db)
    rows = []
    for lead in leads:
        last = latest.get(lead.id)
        if last is None and lead.status == LeadStatus.NEW.value:
            continue
        rows.append(lead_dict(lead, last_message=last))
    rows.sort(key=lambda row: (row["last_message"] or {}).get("created_at") or "", reverse=True)
    return {"threads": rows}


@app.post("/api/replies", dependencies=[Depends(require_token)])
async def post_reply(payload: ReplyIn, db: Session = Depends(db_session)) -> dict:
    """Record an inbound reply typed in by the operator (phone/WhatsApp Web)."""
    from .alerts import conversation
    from .replies import queue_auto_reply, record_inbound

    summary = record_inbound(db, phone=payload.phone, body=payload.body)
    if not summary.get("ok"):
        raise HTTPException(status_code=422, detail="Not a valid Indian mobile number")
    lead = db.get(Lead, summary["lead_id"])
    auto = queue_auto_reply(db, lead, summary.get("auto_reply", ""))
    db.commit()
    return {
        **summary,
        "auto_reply_queued": message_dict(auto) if auto else None,
        "thread": [message_dict(m) for m in conversation(db, lead)],
    }


@app.post("/api/inbound", dependencies=[Depends(require_token)])
async def inbound(payload: ReplyIn, db: Session = Depends(db_session)) -> dict:
    """Alias used by the local bridge to push a received message."""
    return await post_reply(payload, db)


# --- Mode / settings -------------------------------------------------------


@app.post("/api/mode", dependencies=[Depends(require_token)])
def set_mode(payload: ModeIn, db: Session = Depends(db_session)) -> dict:
    """Flip DRY_RUN <-> LIVE. Going live needs an explicit confirmation flag."""
    mode = (payload.mode or "").strip().lower()
    if mode not in ("dry_run", "live"):
        raise HTTPException(status_code=422, detail="mode must be 'dry_run' or 'live'")
    if mode == "live":
        status = transport_status()
        if not status["ready_for_live"]:
            raise HTTPException(
                status_code=409,
                detail="Cannot go live: " + "; ".join(status["problems"]),
            )
        if not payload.confirm:
            raise HTTPException(status_code=409, detail="Live mode requires confirm=true")

    row = db.get(Setting, "send_mode") or Setting(key="send_mode")
    row.value = mode
    db.merge(row)
    db.commit()

    # Apply to the live settings object so the toggle takes effect without a
    # restart; main.py re-applies the stored value on boot.
    settings = get_settings()
    settings.send_mode = mode
    log.warning("send mode switched to %s by operator", mode.upper())
    return {"mode": settings.send_mode, "state": state_payload(db)}


@app.get("/api/settings", dependencies=[Depends(require_token)])
def get_settings_panel(db: Session = Depends(db_session)) -> dict:
    settings = get_settings()
    return {
        "approval_mode": (db.get(Setting, "approval_mode").value
                          if db.get(Setting, "approval_mode") else settings.approval_mode),
        "default_language": settings.default_language,
        "business_hours_start": settings.business_hours_start,
        "business_hours_end": settings.business_hours_end,
        "business_timezone": settings.business_timezone,
        "warmup_week1_cap": settings.warmup_week1_cap,
        "warmup_week2_cap": settings.warmup_week2_cap,
        "warmup_week3_cap": settings.warmup_week3_cap,
        "min_gap_seconds": settings.min_gap_seconds,
        "max_gap_seconds": settings.max_gap_seconds,
        "follow_up_min_gap_days": settings.follow_up_min_gap_days,
        "max_follow_ups": settings.max_follow_ups,
        "llm_provider": settings.llm_provider,
        "founder_name": settings.founder_name,
        "founder_whatsapp": display_phone(settings.founder_whatsapp),
        "transport": transport_status(),
        # Secrets are reported only as "set" or "not set".
        "secrets_set": {
            "meta_access_token": bool(settings.meta_access_token),
            "meta_webhook_secret": bool(settings.meta_webhook_secret),
            "meta_verify_token": bool(settings.meta_verify_token),
            "telegram": bool(settings.telegram_bot_token and settings.telegram_chat_id),
            "llm_key": bool(settings.gemini_api_key or settings.groq_api_key),
        },
    }


@app.post("/api/settings", dependencies=[Depends(require_token)])
def update_settings(payload: SettingsIn, db: Session = Depends(db_session)) -> dict:
    if payload.approval_mode is not None:
        if payload.approval_mode not in ("manual", "auto"):
            raise HTTPException(status_code=422, detail="approval_mode must be manual or auto")
        row = db.get(Setting, "approval_mode") or Setting(key="approval_mode")
        row.value = payload.approval_mode
        db.merge(row)

    if payload.business_hours_start is not None or payload.business_hours_end is not None:
        start = payload.business_hours_start
        end = payload.business_hours_end
        if start is not None and not 0 <= start <= 24:
            raise HTTPException(status_code=422, detail="business_hours_start must be 0-24")
        if end is not None and not 0 <= end <= 24:
            raise HTTPException(status_code=422, detail="business_hours_end must be 0-24")
        settings = get_settings()
        start = settings.business_hours_start if start is None else start
        end = settings.business_hours_end if end is None else end
        if start == end:
            raise HTTPException(status_code=422, detail="Business hours cannot be empty")
        for key, value in (("business_hours_start", start), ("business_hours_end", end)):
            row = db.get(Setting, key) or Setting(key=key)
            row.value = str(value)
            db.merge(row)
        # Apply to the live settings object so the change takes effect at once.
        settings.business_hours_start = start
        settings.business_hours_end = end

    if payload.approval_mode is not None:
        get_settings().approval_mode = payload.approval_mode

    db.commit()
    return {"settings": get_settings_panel(db), "state": state_payload(db)}


# --- Meta webhook ----------------------------------------------------------


@app.get("/webhook/whatsapp")
def webhook_verify(request: Request) -> Response:
    """Meta's subscription handshake: echo hub.challenge when the token matches."""
    settings = get_settings()
    params = request.query_params
    mode = params.get("hub.mode", "")
    token = params.get("hub.verify_token", "")
    challenge = params.get("hub.challenge", "")
    if not settings.meta_verify_token:
        return PlainTextResponse("verify token not configured", status_code=503)
    if mode != "subscribe" or not hmac.compare_digest(token, settings.meta_verify_token):
        return PlainTextResponse("forbidden", status_code=403)
    return PlainTextResponse(challenge, status_code=200)


def _parse_meta_events(payload: dict) -> list[dict]:
    """Flatten Meta's nested webhook body into simple events."""
    events: list[dict] = []
    for entry in payload.get("entry") or []:
        for change in entry.get("changes") or []:
            value = change.get("value") or {}
            contacts = {
                (c.get("wa_id") or ""): (c.get("profile") or {}).get("name", "")
                for c in value.get("contacts") or []
            }
            for msg in value.get("messages") or []:
                events.append(
                    {
                        "kind": "message",
                        "id": msg.get("id", ""),
                        "from": msg.get("from", ""),
                        "type": msg.get("type", ""),
                        "text": (msg.get("text") or {}).get("body", ""),
                        "name": contacts.get(msg.get("from", ""), ""),
                        "timestamp": msg.get("timestamp", ""),
                    }
                )
            for status in value.get("statuses") or []:
                events.append(
                    {
                        "kind": "status",
                        "id": status.get("id", ""),
                        "status": status.get("status", ""),
                        "recipient": status.get("recipient_id", ""),
                    }
                )
    return events


@app.post("/webhook/whatsapp")
async def webhook_receive(request: Request) -> Response:
    """Signed inbound webhook. Unsigned or badly signed bodies are refused."""
    settings = get_settings()
    raw = await request.body()
    signature = request.headers.get("x-hub-signature-256")
    if not verify_signature(raw, signature, settings.meta_webhook_secret):
        log.warning("rejected webhook with bad or missing signature")
        return JSONResponse({"error": "invalid signature"}, status_code=403)

    try:
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return JSONResponse({"error": "invalid json"}, status_code=400)

    from .replies import queue_auto_reply, record_inbound

    handled = 0
    with session_scope() as db:
        for event in _parse_meta_events(payload):
            if event["kind"] == "message" and event["type"] == "text" and event["text"]:
                summary = record_inbound(
                    db,
                    phone=event["from"],
                    body=event["text"],
                    external_id=event["id"],
                )
                if summary.get("ok") and not summary.get("duplicate"):
                    lead = db.get(Lead, summary["lead_id"])
                    if lead is not None and summary.get("auto_reply"):
                        queue_auto_reply(db, lead, summary["auto_reply"])
                    handled += 1
            elif event["kind"] == "status":
                _apply_status(db, event)

    return JSONResponse({"received": True, "handled": handled})


def _apply_status(db: Session, event: dict) -> None:
    """Mirror delivery/read receipts onto the outbound message row."""
    mapping = {
        "sent": MessageStatus.SENT.value,
        "delivered": MessageStatus.DELIVERED.value,
        "read": MessageStatus.READ.value,
        "failed": MessageStatus.FAILED.value,
    }
    target = mapping.get(event.get("status", ""))
    if not target:
        return
    message = db.execute(
        select(Message).where(Message.wa_message_id == event.get("id", ""))
    ).scalars().first()
    if message is None:
        return
    rank = {
        MessageStatus.SENT.value: 1,
        MessageStatus.DELIVERED.value: 2,
        MessageStatus.READ.value: 3,
        MessageStatus.FAILED.value: 4,
    }
    if rank.get(target, 0) >= rank.get(message.status, 0):
        message.status = target


# --- Dashboard -------------------------------------------------------------


@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request) -> Response:
    """Serve the dashboard shell; the page itself asks for the token."""
    settings = get_settings()
    if not settings.api_token:
        return HTMLResponse(_token_setup_page(), status_code=503)
    page = (TEMPLATE_DIR / "dashboard.html").read_text(encoding="utf-8")
    return HTMLResponse(page)


@app.get("/favicon.ico", include_in_schema=False)
def favicon() -> Response:
    return Response(status_code=204)


def _token_setup_page() -> str:
    return """<!doctype html><html><head><meta charset="utf-8">
<title>Setup required</title>
<style>body{font-family:system-ui,sans-serif;background:#0b141a;color:#e9edef;
display:flex;align-items:center;justify-content:center;height:100vh;margin:0}
.card{max-width:560px;background:#111b21;padding:32px;border-radius:12px;
border:1px solid #22343c}h1{font-size:20px;margin:0 0 12px}code{background:#202c33;
padding:2px 6px;border-radius:4px;color:#25d366}p{line-height:1.6;color:#8696a0}</style>
</head><body><div class="card"><h1>API_TOKEN is not set</h1>
<p>The dashboard will not start without an operator token, because these endpoints
can send WhatsApp messages from your number.</p>
<p>Generate one and add it to <code>.env</code>:</p>
<p><code>python -c "import secrets;print('API_TOKEN='+secrets.token_urlsafe(32))" &gt;&gt; .env</code></p>
<p>Then restart the server.</p></div></body></html>"""
