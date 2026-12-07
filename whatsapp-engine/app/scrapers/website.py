"""Direct website crawling: contacts plus website-quality gaps.

The gap analysis is what makes the cold email personal: "aapki site mobile par
slow hai" beats a generic pitch. Everything here works on fetched HTML, so the
parsers are pure functions and fully testable.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse

from .base import extract_emails, extract_phones, extract_socials, extract_whatsapp

CONTACT_PATHS = ("", "/contact", "/contact-us", "/about", "/about-us", "/reach-us")

_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.DOTALL)
_VIEWPORT_RE = re.compile(r'<meta[^>]+name="viewport"[^>]*>', re.I)
_DESCRIPTION_RE = re.compile(r'<meta[^>]+name="description"[^>]+content="([^"]*)"', re.I)
_WHATSAPP_CTA_RE = re.compile(r"(wa\.me|api\.whatsapp\.com|whatsapp)", re.I)
_FORM_RE = re.compile(r"<form[^>]*>", re.I)
_HTTPS_RE = re.compile(r"^https://", re.I)
_FLASH_RE = re.compile(r"\.swf|shockwave|marquee|<frameset", re.I)
_COPYRIGHT_RE = re.compile(r"(?:©|&copy;|&#169;|copyright)\s*(\d{4})", re.I)


@dataclass
class WebsiteAudit:
    url: str = ""
    reachable: bool = False
    status_code: int = 0
    https: bool = False
    mobile_friendly: bool = False
    has_whatsapp_cta: bool = False
    has_contact_form: bool = False
    has_meta_description: bool = False
    outdated: bool = False
    title: str = ""
    copyright_year: int | None = None
    gaps: list[str] = field(default_factory=list)
    emails: list[str] = field(default_factory=list)
    phones: list[str] = field(default_factory=list)
    whatsapp: str = ""
    instagram: str = ""
    facebook: str = ""
    pages_crawled: int = 0

    def as_dict(self) -> dict:
        return {
            "url": self.url,
            "reachable": self.reachable,
            "status_code": self.status_code,
            "https": self.https,
            "mobile_friendly": self.mobile_friendly,
            "has_whatsapp_cta": self.has_whatsapp_cta,
            "has_contact_form": self.has_contact_form,
            "has_meta_description": self.has_meta_description,
            "outdated": self.outdated,
            "title": self.title,
            "copyright_year": self.copyright_year,
            "gaps": self.gaps,
            "emails": self.emails,
            "phones": self.phones,
            "whatsapp": self.whatsapp,
            "instagram": self.instagram,
            "facebook": self.facebook,
            "pages_crawled": self.pages_crawled,
        }


def analyse_website(html: str, *, url: str = "", load_ms: int | None = None) -> WebsiteAudit:
    """Score one fetched page for the gaps that justify a rebuild."""
    audit = WebsiteAudit(url=url, reachable=bool(html), status_code=200 if html else 0)
    if not html:
        audit.gaps = ["unreachable"]
        return audit

    title = _TITLE_RE.search(html)
    audit.title = re.sub(r"\s+", " ", title.group(1)).strip()[:200] if title else ""
    audit.https = bool(_HTTPS_RE.match(url)) if url else False
    audit.mobile_friendly = bool(_VIEWPORT_RE.search(html))
    audit.has_whatsapp_cta = bool(_WHATSAPP_CTA_RE.search(html))
    audit.has_contact_form = bool(_FORM_RE.search(html))
    description = _DESCRIPTION_RE.search(html)
    audit.has_meta_description = bool(description and description.group(1).strip())

    year = _COPYRIGHT_RE.search(html)
    audit.copyright_year = int(year.group(1)) if year else None
    audit.outdated = bool(_FLASH_RE.search(html)) or (
        audit.copyright_year is not None and audit.copyright_year < 2022
    )

    audit.emails = extract_emails(html)
    audit.phones = extract_phones(html)
    audit.whatsapp = extract_whatsapp(html)
    audit.instagram, audit.facebook = extract_socials(html)

    gaps: list[str] = []
    if url and not audit.https:
        gaps.append("no_https")
    if not audit.mobile_friendly:
        gaps.append("not_mobile")
    if not audit.has_whatsapp_cta:
        gaps.append("no_whatsapp_cta")
    if not audit.has_contact_form:
        gaps.append("no_contact_form")
    if audit.outdated:
        gaps.append("outdated")
    if not audit.has_meta_description:
        gaps.append("no_meta")
    if load_ms is not None and load_ms > 4000:
        gaps.append("slow_site")

    audit.gaps = gaps
    return audit


def contact_pages(base_url: str, max_pages: int = 3) -> list[str]:
    """The URLs worth fetching for contact details, in priority order."""
    base = base_url if "://" in base_url else f"https://{base_url}"
    parsed = urlparse(base)
    root = f"{parsed.scheme}://{parsed.netloc}"
    urls = [base]
    for path in CONTACT_PATHS[1:]:
        if len(urls) >= max_pages:
            break
        urls.append(urljoin(root + "/", path.lstrip("/")))
    return urls[:max_pages]


def merge_audits(audits: list[WebsiteAudit]) -> WebsiteAudit:
    """Combine the homepage audit with its contact pages."""
    if not audits:
        return WebsiteAudit(gaps=["unreachable"])
    primary = audits[0]
    primary.pages_crawled = len(audits)
    for extra in audits[1:]:
        for email in extra.emails:
            if email not in primary.emails:
                primary.emails.append(email)
        for phone in extra.phones:
            if phone not in primary.phones:
                primary.phones.append(phone)
        primary.whatsapp = primary.whatsapp or extra.whatsapp
        primary.instagram = primary.instagram or extra.instagram
        primary.facebook = primary.facebook or extra.facebook
    return primary
