"""Indian business directories: Justdial, IndiaMART, Yellow Pages.

All three are server-rendered listings, so one tolerant parser handles them:
each directory uses a different wrapper class, but the useful data always sits
in a card containing a business name, a phone number and sometimes a website.
"""

from __future__ import annotations

import re
from urllib.parse import quote_plus

from .base import (
    RawLead,
    clean_phone,
    domain_of,
    extract_emails,
    extract_phones,
    extract_whatsapp,
    pick_best_email,
)

DIRECTORIES = {
    "justdial": {
        "url": "https://www.justdial.com/{city}/{category}",
        "name_class": r"(?:jdName|lng_hl|resultbox_title_anchor|store-name)",
    },
    "indiamart": {
        "url": "https://dir.indiamart.com/search.mp?ss={category}&cq={city}",
        "name_class": r"(?:lcname|company-name|prd-name)",
    },
    "yellowpages": {
        "url": "https://www.yellowpages.in/search?q={category}&l={city}",
        "name_class": r"(?:business-name|listing-name|result-title)",
    },
}

_CARD_SPLIT_RE = re.compile(r'(?=<(?:li|div)[^>]+class="[^"]*(?:resultbox|card|listing|store)[^"]*")', re.I)
_WEBSITE_RE = re.compile(r'href="(https?://(?!www\.(?:justdial|indiamart|yellowpages)\.)[^"]+)"', re.I)
_TAG_RE = re.compile(r"<[^>]+>")


def build_directory_url(directory: str, category: str, city: str) -> str:
    template = DIRECTORIES.get(directory, DIRECTORIES["justdial"])["url"]
    return template.format(category=quote_plus(category), city=quote_plus(city))


def _text(fragment: str) -> str:
    return re.sub(r"\s+", " ", _TAG_RE.sub(" ", fragment)).strip()


def parse_directory(
    html: str, *, directory: str = "justdial", category: str = "", city: str = ""
) -> list[RawLead]:
    """Parse listing cards from any of the supported directories."""
    if not html:
        return []

    name_pattern = DIRECTORIES.get(directory, DIRECTORIES["justdial"])["name_class"]
    leads: list[RawLead] = []
    seen: set[str] = set()

    for block in _CARD_SPLIT_RE.split(html):
        name_match = re.search(
            rf'class="[^"]*(?:{name_pattern})[^"]*"[^>]*>\s*(?:<[^>]+>)*\s*([^<]{{2,120}})',
            block,
            re.I,
        )
        if not name_match:
            continue
        name = _text(name_match.group(1))
        if not name or name.lower() in seen:
            continue
        seen.add(name.lower())

        text = _text(block)
        phones = extract_phones(text)
        emails = extract_emails(block)
        website_match = _WEBSITE_RE.search(block)
        website = website_match.group(1) if website_match else ""
        address_match = re.search(r"([A-Z][^|]{10,90}(?:Road|Rd|Street|Nagar|Colony|Complex|Market|Chowk|Pune|Mumbai|Nashik)[^|]{0,40})", text)

        leads.append(
            RawLead(
                business_name=name,
                category=category,
                city=city,
                area=_text(address_match.group(1)) if address_match else "",
                address=_text(address_match.group(1)) if address_match else "",
                phone=phones[0] if phones else "",
                whatsapp=extract_whatsapp(block),
                email=pick_best_email(emails),
                website=website,
                has_website=bool(website),
                website_gaps=[] if website else ["no_website"],
                source=directory,
                source_url=build_directory_url(directory, category, city),
                raw={"domain": domain_of(website)},
            )
        )

    return leads


def parse_listing_json(payload: dict, *, directory: str = "indiamart", category: str = "", city: str = "") -> list[RawLead]:
    """Directory search APIs that return JSON (IndiaMART widget endpoints)."""
    rows = payload.get("results") or payload.get("data") or []
    if not isinstance(rows, list):
        return []

    leads: list[RawLead] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = str(row.get("company_name") or row.get("name") or row.get("title") or "").strip()
        if not name:
            continue
        website = str(row.get("website") or row.get("url") or "")
        leads.append(
            RawLead(
                business_name=name,
                category=category or str(row.get("category") or ""),
                city=city or str(row.get("city") or ""),
                address=str(row.get("address") or ""),
                phone=clean_phone(str(row.get("phone") or row.get("mobile") or "")),
                email=pick_best_email(extract_emails(str(row.get("email") or ""))),
                website=website,
                has_website=bool(website),
                website_gaps=[] if website else ["no_website"],
                source=directory,
                source_url=build_directory_url(directory, category, city),
                raw=row,
            )
        )
    return leads
