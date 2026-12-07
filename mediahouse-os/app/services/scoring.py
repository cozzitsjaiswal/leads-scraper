"""Deterministic lead scoring (0-100).

A lead is worth calling when it has a reachable decision maker, a real gap we
can fix, and enough business activity to pay for a website. The score is
computed locally so it never depends on an LLM being available; the LLM only
adds a human-readable reason.
"""

from __future__ import annotations

from ..models import Lead
from ..scrapers.base import is_role_address

# Categories where a website converts well and the owner is reachable.
HIGH_VALUE_CATEGORIES = {
    "interior_designer": 22,
    "architect": 20,
    "photographer": 18,
    "boutique": 17,
    "salon": 15,
    "gym": 15,
    "event_planner": 18,
    "real_estate": 16,
    "restaurant": 12,
    "travel": 12,
    "car_workshop": 12,
    "retail": 10,
}

GAP_WEIGHTS = {
    "no_website": 26,
    "unreachable": 24,
    "not_mobile": 12,
    "no_whatsapp_cta": 10,
    "outdated": 12,
    "no_https": 6,
    "no_contact_form": 5,
    "slow_site": 8,
    "no_meta": 3,
}


def gaps_of(lead: Lead | object) -> list[str]:
    raw = getattr(lead, "website_gaps", "") or ""
    if isinstance(raw, list):
        return [str(item) for item in raw]
    return [tag.strip() for tag in str(raw).split(",") if tag.strip()]


def score_lead(lead: Lead | object) -> tuple[int, str]:
    """Return (score, human reason). Pure: no I/O, no randomness."""
    score = 20.0
    reasons: list[str] = []

    category = (getattr(lead, "category", "") or "").lower().replace(" ", "_").replace("-", "_")
    category_points = HIGH_VALUE_CATEGORIES.get(category, 8)
    score += category_points
    if category_points >= 17:
        reasons.append(f"high-value category ({category})")

    gaps = gaps_of(lead)
    gap_points = min(40, sum(GAP_WEIGHTS.get(gap, 4) for gap in gaps))
    if gap_points:
        score += gap_points
        reasons.append(f"website gaps: {', '.join(gaps)}")

    if getattr(lead, "phone", ""):
        score += 12
        reasons.append("direct phone number")
    if getattr(lead, "whatsapp", ""):
        score += 6
        reasons.append("WhatsApp reachable")

    email = (getattr(lead, "email", "") or "").lower()
    if email:
        if is_role_address(email):
            score += 2
        else:
            score += 10
            reasons.append("named owner email")
    if getattr(lead, "instagram", ""):
        score += 4
        reasons.append("active Instagram")

    if getattr(lead, "city", ""):
        score += 3

    if getattr(lead, "is_medical", False):
        score = 0
        reasons = ["excluded: medical business"]

    final = int(max(0, min(100, round(score))))
    return final, "; ".join(reasons)


def tier(score: int) -> str:
    if score >= 80:
        return "hot"
    if score >= 60:
        return "warm"
    if score >= 40:
        return "cool"
    return "cold"
