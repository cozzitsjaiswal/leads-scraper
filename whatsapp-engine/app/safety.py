"""Anti-spam guardrails. Every send must pass ``check_can_send`` first.

The functions here are deliberately small and pure where possible, because
they encode policy the founder cannot afford to get wrong:

* wrong number normalisation = messaging a stranger (and a ban risk),
* a bad time window = messages at 2am,
* a broken cap = a burst that gets the number restricted.
"""

from __future__ import annotations

import random
import re
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import get_settings
from .models import BlacklistedPhone, Lead, OptOut, SendLedger

# Indian mobile numbers start with 6-9 and are 10 digits long.
INDIAN_MOBILE_RE = re.compile(r"^[6-9]\d{9}$")

MEDICAL_WORDS = frozenset(
    {
        "clinic", "hospital", "doctor", "dr", "dental", "dentist", "orthodont",
        "medical", "medicine", "pharmacy", "chemist", "diagnostic", "pathology",
        "polyclinic", "nursing home", "maternity", "pediatric", "paediatric",
        "cardiology", "dermatology", "dermatologist", "gynecologist",
        "gynaecologist", "orthopedic", "physiotherapy", "physio", "ayurveda",
        "homeopathy", "veterinary", "eye care", "eyecare", "optician",
        "healthcare", "health care", "surgery", "surgeon", "scan centre",
        "scan center", "blood bank", "rehab", "de-addiction", "ivf",
    }
)


class Blocked(Exception):
    """Raised when a send is refused. ``reason`` is machine-readable."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


# --- Phone numbers -----------------------------------------------------------


def normalize_phone(raw: str | None) -> str:
    """Return a bare 10-digit Indian mobile number, or "" when unusable.

    Handles the shapes a CSV actually contains: ``+91 98220 12345``,
    ``098220-12345``, ``91 9822012345``, ``0091...``, and numbers pasted with a
    trailing ``.0`` from a spreadsheet export.
    """
    if raw is None:
        return ""
    text = str(raw).strip()
    if text.lower().endswith(".0"):
        text = text[:-2]
    digits = re.sub(r"\D", "", text)
    if not digits:
        return ""

    if digits.startswith("0091"):
        digits = digits[4:]
    elif digits.startswith("91") and len(digits) > 10:
        digits = digits[2:]
    elif digits.startswith("0") and len(digits) > 10:
        digits = digits[1:]

    if len(digits) > 10:
        return ""
    # Short numbers are landlines/typos: refuse rather than guess a mobile.
    if len(digits) != 10 or not INDIAN_MOBILE_RE.match(digits):
        return ""
    return digits


def to_e164(phone: str) -> str:
    """Bare number -> ``+91XXXXXXXXXX`` for the provider."""
    normalized = normalize_phone(phone)
    return f"+91{normalized}" if normalized else ""


def display_phone(phone: str) -> str:
    normalized = normalize_phone(phone)
    if not normalized:
        return ""
    return f"+91 {normalized[:5]} {normalized[5:]}"


# --- Medical exclusion -------------------------------------------------------


def is_medical(*fields: str | None) -> bool:
    """True if any field names a medical business.

    Token matching rather than substring: ``"dr"`` must not match "Dravidian
    Interiors", and "clinic" must still catch "Smile Clinic".
    """
    for value in fields:
        if not value:
            continue
        lowered = str(value).lower()
        words = re.findall(r"[a-z]+", lowered)
        if any(word in MEDICAL_WORDS for word in words):
            return True
        # Multi-word phrases ("health care", "nursing home") survive the split.
        collapsed = " ".join(words)
        if any(" " in phrase and phrase in collapsed for phrase in MEDICAL_WORDS):
            return True
    return False


# --- Business hours ----------------------------------------------------------


def tzinfo():
    try:
        return ZoneInfo(get_settings().business_timezone)
    except (ZoneInfoNotFoundError, ValueError):  # pragma: no cover - tzdata missing
        # IST is UTC+5:30 with no DST; a fixed offset is a safe fallback.
        return timezone(timedelta(hours=5, minutes=30), name="IST")


def now_local() -> datetime:
    return datetime.now(tzinfo())


def is_within_business_hours(at: datetime | None = None) -> bool:
    settings = get_settings()
    local = (at or now_local()).astimezone(tzinfo())
    start = time(hour=settings.business_hours_start)
    end = time(hour=settings.business_hours_end)
    return start <= local.time() < end


def next_business_window_start(at: datetime | None = None) -> datetime:
    """The next moment sending is allowed (today 10:00, or tomorrow 10:00)."""
    settings = get_settings()
    local = (at or now_local()).astimezone(tzinfo())
    start = time(hour=settings.business_hours_start)
    candidate = local.replace(hour=start.hour, minute=0, second=0, microsecond=0)
    if candidate <= local:
        candidate += timedelta(days=1)
    return candidate.astimezone(timezone.utc)


# --- Warm-up -----------------------------------------------------------------


def daily_cap_for(day_number: int) -> int:
    """Progressive ramp: week 1 -> 10, week 2 -> 20, then the steady maximum."""
    settings = get_settings()
    if day_number <= 0:
        return 0
    ramp = max(1, settings.warmup_ramp_days)
    if day_number <= ramp:
        return settings.warmup_week1_cap
    if day_number <= ramp * 2:
        return settings.warmup_week2_cap
    return settings.warmup_week3plus_cap


def instance_age_days(db: Session, at: datetime | None = None) -> int:
    """Days since the first ledger entry, i.e. how far into the ramp we are.

    Counting from the first *attempt* rather than process start means a
    restart cannot reset the ramp to week 1 and a long-running instance cannot
    skip it.
    """
    first = db.execute(select(func.min(SendLedger.sent_at))).scalar_one()
    if first is None:
        return 1  # first ever send: day 1 of the ramp
    at = at or datetime.now(timezone.utc)
    if first.tzinfo is None:
        first = first.replace(tzinfo=timezone.utc)
    return max(1, (at - first).days + 1)


def today_cap(db: Session, at: datetime | None = None) -> int:
    return daily_cap_for(instance_age_days(db, at))


def ist_day_bounds(at: datetime | None = None) -> tuple[datetime, datetime]:
    """UTC bounds of the current IST calendar day (a cap is per local day)."""
    local = (at or now_local()).astimezone(tzinfo())
    start_local = local.replace(hour=0, minute=0, second=0, microsecond=0)
    end_local = start_local + timedelta(days=1)
    return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)


def sends_today(db: Session, at: datetime | None = None, *, live_only: bool = False) -> int:
    start, end = ist_day_bounds(at)
    query = select(func.count(SendLedger.id)).where(
        SendLedger.sent_at >= start, SendLedger.sent_at < end
    )
    if live_only:
        query = query.where(SendLedger.status == "live")
    return int(db.execute(query).scalar_one() or 0)


def latest_attempt(db: Session) -> datetime | None:
    value = db.execute(select(func.max(SendLedger.sent_at))).scalar_one()
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


# --- Pacing ------------------------------------------------------------------


def jitter_seconds(rng: random.Random | None = None) -> float:
    """Random pause between two sends, inside the configured window."""
    settings = get_settings()
    low, high = settings.min_gap_seconds, settings.max_gap_seconds
    if high < low:
        low, high = high, low
    rng = rng or random.SystemRandom()
    return round(rng.uniform(low, high), 2)


def typing_seconds(body: str, rng: random.Random | None = None) -> float:
    """Time a human would plausibly spend typing this message."""
    settings = get_settings()
    rng = rng or random.SystemRandom()
    estimated = settings.typing_base_seconds + len(body) * settings.typing_seconds_per_char
    # A little variance: humans are not metronomes.
    estimated *= rng.uniform(0.85, 1.15)
    return round(min(estimated, settings.typing_max_seconds), 2)


def pacing_delay(db: Session, rng: random.Random | None = None) -> float:
    """Seconds to wait before the next send, honouring the minimum gap."""
    settings = get_settings()
    last = latest_attempt(db)
    if last is None:
        return 0.0
    elapsed = (datetime.now(timezone.utc) - last).total_seconds()
    required = jitter_seconds(rng)
    remaining = required - elapsed
    return max(0.0, round(remaining, 2)) if remaining > 0 else 0.0


# --- Suppression -------------------------------------------------------------


def is_suppressed(db: Session, phone: str) -> str:
    """Reason string when this number must never be contacted, else ""."""
    normalized = normalize_phone(phone)
    if not normalized:
        return "invalid_phone"
    if db.execute(select(OptOut).where(OptOut.phone == normalized)).scalars().first():
        return "opted_out"
    if db.execute(select(BlacklistedPhone).where(BlacklistedPhone.phone_e164 == normalized)).scalars().first():
        return "blacklisted"
    return ""


def suppress(
    db: Session, phone: str, *, reason: str = "requested", blacklist: bool = False
) -> None:
    """Add a number to the permanent suppression list. Idempotent."""
    normalized = normalize_phone(phone)
    if not normalized:
        return
    from .models import OptOut as _OptOut

    if not db.execute(select(_OptOut).where(_OptOut.phone == normalized)).scalars().first():
        db.add(_OptOut(phone=normalized, reason=reason[:200]))
    if blacklist and not db.execute(
        select(BlacklistedPhone).where(BlacklistedPhone.phone_e164 == normalized)
    ).scalars().first():
        db.add(BlacklistedPhone(phone_e164=normalized, reason=reason[:200]))

    lead = db.execute(select(Lead).where(Lead.phone == normalized)).scalars().first()
    if lead is not None:
        lead.opted_out = True
        lead.opted_out_at = datetime.now(timezone.utc)
        lead.opted_out_reason = reason[:200]
        lead.status = "opted_out"
    db.flush()


# --- The gate ----------------------------------------------------------------


@dataclass
class SendDecision:
    allowed: bool
    reason: str = ""
    detail: str = ""
    scheduled_for: datetime | None = None
    wait_seconds: float = 0.0


def check_can_send(
    db: Session,
    lead: Lead,
    *,
    at: datetime | None = None,
    ignore_pacing: bool = False,
) -> SendDecision:
    """Fail-closed pre-send gate. Anything uncertain is a refusal.

    ``ignore_pacing`` exists for the worker, which waits out the gap itself
    before calling; every other caller keeps the pacing check.
    """
    settings = get_settings()
    now = at or datetime.now(timezone.utc)

    if lead.opted_out:
        return SendDecision(False, "opted_out", "Lead asked not to be contacted")
    suppressed = is_suppressed(db, lead.phone)
    if suppressed:
        return SendDecision(False, suppressed, "Number is on the suppression list")
    if settings.skip_medical and (
        lead.is_medical
        or is_medical(lead.business_name, lead.category, lead.contact_name)
    ):
        return SendDecision(False, "medical_excluded", "Medical businesses are never contacted")
    if not normalize_phone(lead.phone):
        return SendDecision(False, "invalid_phone", "Lead has no usable Indian mobile number")

    if not is_within_business_hours(now):
        if settings.queue_outside_hours:
            return SendDecision(
                False,
                "outside_hours",
                "Outside sending hours; scheduled for the next window",
                scheduled_for=next_business_window_start(now),
            )
        return SendDecision(False, "outside_hours", "Outside sending hours")

    cap = today_cap(db, now)
    used = sends_today(db, now)
    if used >= cap:
        return SendDecision(
            False, "daily_cap", f"Daily warm-up cap reached ({used}/{cap})"
        )

    if not ignore_pacing:
        wait = pacing_delay(db)
        if wait > 0:
            return SendDecision(
                False, "pacing", f"Waiting {wait:.0f}s between sends", wait_seconds=wait
            )

    return SendDecision(True)


def follow_up_due(db: Session, lead: Lead, at: datetime | None = None) -> bool:
    """True when the polite single follow-up is allowed now."""
    settings = get_settings()
    if lead.opted_out or lead.last_sent_at is None:
        return False
    if lead.follow_ups_sent >= settings.max_follow_ups:
        return False
    now = at or datetime.now(timezone.utc)
    last = lead.last_sent_at
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    return now >= last + timedelta(days=settings.follow_up_min_gap_days)