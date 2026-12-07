"""Shared scraper types, normalisation and contact extraction helpers."""

from __future__ import annotations

import re
from dataclasses import dataclass, field, asdict
from urllib.parse import urlparse

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
PHONE_RE = re.compile(r"(?:\+?91[\s\-]?)?(?:\(?0?\)?[\s\-]?)?([6-9]\d{9})\b")
TEL_RE = re.compile(r"tel:([+0-9\s\-()]{7,20})", re.IGNORECASE)
WHATSAPP_RE = re.compile(r"(?:wa\.me/|api\.whatsapp\.com/send\?phone=|whatsapp\.com/send\?phone=)(\+?\d{7,15})", re.IGNORECASE)
INSTAGRAM_RE = re.compile(r"instagram\.com/([A-Za-z0-9_.]{2,40})", re.IGNORECASE)
FACEBOOK_RE = re.compile(r"facebook\.com/([A-Za-z0-9_.\-]{2,60})", re.IGNORECASE)

# Addresses that are never a business owner.
ROLE_MAILBOXES = {
    "info", "contact", "support", "sales", "admin", "hello", "help", "office",
    "enquiry", "enquiries", "inquiry", "care", "service", "services", "team",
    "billing", "accounts", "marketing", "hr", "jobs", "career", "careers",
    "noreply", "no-reply", "donotreply", "postmaster", "webmaster", "privacy",
    "legal", "feedback", "reachus", "connect", "mail", "email", "query",
    "queries", "orders", "booking", "bookings", "appointments", "desk",
}

DISPOSABLE_DOMAINS = {
    "mailinator.com", "tempmail.com", "guerrillamail.com", "10minutemail.com",
    "yopmail.com", "trashmail.com", "sharklasers.com", "throwawaymail.com",
}

# Files/asset extensions that must never be treated as an email domain.
_ASSET_EXTENSIONS = (
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".css", ".js", ".ico",
    ".woff", ".woff2", ".ttf", ".pdf", ".mp4", ".zip",
)


@dataclass
class RawLead:
    """One discovered business, before CRM persistence."""

    business_name: str = ""
    category: str = ""
    city: str = ""
    area: str = ""
    email: str = ""
    phone: str = ""
    whatsapp: str = ""
    website: str = ""
    instagram: str = ""
    facebook: str = ""
    address: str = ""
    maps_url: str = ""
    source: str = "manual"
    source_url: str = ""
    has_website: bool = False
    website_gaps: list[str] = field(default_factory=list)
    language: str = "hinglish"
    raw: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


def domain_of(url: str) -> str:
    if not url:
        return ""
    parsed = urlparse(url if "://" in url else f"https://{url}")
    host = (parsed.netloc or parsed.path).lower().removeprefix("www.")
    return host.split("/")[0]


def clean_phone(raw: str) -> str:
    """Indian mobile normalisation -> 10 digits, or '' when not a mobile."""
    digits = re.sub(r"\D", "", raw or "")
    if not digits:
        return ""
    if digits.startswith("91") and len(digits) >= 12:
        digits = digits[-10:]
    if digits.startswith("0") and len(digits) == 11:
        digits = digits[1:]
    if len(digits) == 10 and digits[0] in "6789":
        return digits
    return ""


def is_role_address(email: str) -> bool:
    local = (email or "").split("@")[0].lower().strip()
    if not local:
        return False
    tokens = re.split(r"[._+\-]+", local)
    return any(token in ROLE_MAILBOXES for token in tokens) or local in ROLE_MAILBOXES


def extract_emails(text: str) -> list[str]:
    """Unique, lowercased, filtered addresses in order of appearance."""
    seen: list[str] = []
    for match in EMAIL_RE.findall(text or ""):
        address = match.strip(".,;:()<>\"'").lower()
        if address.endswith(_ASSET_EXTENSIONS):
            continue
        if address.split("@")[-1] in DISPOSABLE_DOMAINS:
            continue
        if address not in seen:
            seen.append(address)
    return seen


def extract_phones(text: str) -> list[str]:
    phones: list[str] = []
    for raw in PHONE_RE.findall(text or ""):
        phone = clean_phone(raw)
        if phone and phone not in phones:
            phones.append(phone)
    for raw in TEL_RE.findall(text or ""):
        phone = clean_phone(raw)
        if phone and phone not in phones:
            phones.append(phone)
    return phones


def extract_whatsapp(text: str) -> str:
    match = WHATSAPP_RE.search(text or "")
    return clean_phone(match.group(1)) if match else ""


def extract_socials(text: str) -> tuple[str, str]:
    ig = INSTAGRAM_RE.search(text or "")
    fb = FACEBOOK_RE.search(text or "")
    instagram = f"https://instagram.com/{ig.group(1)}" if ig else ""
    facebook = f"https://facebook.com/{fb.group(1)}" if fb else ""
    return instagram, facebook


def pick_best_email(emails: list[str]) -> str:
    """Prefer a named owner address over a role mailbox."""
    if not emails:
        return ""
    named = [address for address in emails if not is_role_address(address)]
    return (named or emails)[0]
