"""Google Maps source.

Google Maps has no free public API, so this module parses the public search
results page. Two parse paths are supported:

  * ``parse_maps_embedded``  - the ``APP_INITIALIZATION_STATE`` blob in the HTML
  * ``parse_maps_dom``       - the server-rendered list of place cards

Both are pure functions so the whole pipeline is testable without network.
"""

from __future__ import annotations

import json
import re
from urllib.parse import quote_plus

from .base import RawLead, clean_phone, domain_of

MAPS_SEARCH_URL = "https://www.google.com/maps/search/{query}"

# "Name · 4.6 ★ (123)" style card text, tolerant of the many Maps layouts.
_CARD_NAME_RE = re.compile(r'aria-label="([^"]{3,120})"')
_RATING_RE = re.compile(r"(\d\.\d)\s*★")
_REVIEWS_RE = re.compile(r"\((\d{1,6})\)")
_PHONE_RE = re.compile(r"(\+91[\s\-]?\d{5}[\s\-]?\d{5})")


def build_search_url(category: str, city: str) -> str:
    return MAPS_SEARCH_URL.format(query=quote_plus(f"{category} in {city}"))


def parse_maps_dom(html: str, *, category: str = "", city: str = "") -> list[RawLead]:
    """Parse place cards out of a rendered Maps results page."""
    if not html:
        return []

    leads: list[RawLead] = []
    seen: set[str] = set()

    # Each card carries a place link with a name in the aria-label.
    blocks = re.split(r'(?=<a[^>]+href="/maps/place/)', html)
    for block in blocks:
        if 'href="/maps/place/' not in block:
            continue
        name_match = _CARD_NAME_RE.search(block)
        if not name_match:
            continue
        name = name_match.group(1).strip()
        if not name or name.lower() in seen:
            continue
        seen.add(name.lower())

        rating_match = _RATING_RE.search(block)
        reviews_match = _REVIEWS_RE.search(block)
        phone_match = _PHONE_RE.search(block)
        link_match = re.search(r'href="(/maps/place/[^"]+)"', block)

        leads.append(
            RawLead(
                business_name=name,
                category=category,
                city=city,
                phone=clean_phone(phone_match.group(1)) if phone_match else "",
                maps_url=(
                    f"https://www.google.com{link_match.group(1)}" if link_match else ""
                ),
                source="google_maps",
                source_url=build_search_url(category, city),
                raw={
                    "rating": float(rating_match.group(1)) if rating_match else None,
                    "reviews": int(reviews_match.group(1)) if reviews_match else None,
                },
            )
        )
    return leads


def parse_maps_embedded(html: str, *, category: str = "", city: str = "") -> list[RawLead]:
    """Parse the ``window.APP_INITIALIZATION_STATE=`` payload for business rows.

    Google ships a deep JSON array here. The shape changes often, so instead of
    walking fixed indexes this scans for tuples that look like a place:
    a name followed by an address string and an optional website URL.
    """
    if not html:
        return []

    match = re.search(r"APP_INITIALIZATION_STATE\s*=\s*(\[.*?\]);", html, re.DOTALL)
    if not match:
        return []
    try:
        payload = json.loads(match.group(1))
    except json.JSONDecodeError:
        return []

    leads: list[RawLead] = []
    seen: set[str] = set()

    def walk(node) -> None:
        if isinstance(node, list):
            for item in node:
                walk(item)
            return
        if not isinstance(node, dict):
            return

        name = node.get("name") or node.get("title")
        if isinstance(name, str) and 2 < len(name) < 120:
            website = node.get("website") or node.get("url") or ""
            if isinstance(website, str) and "google.com" in website:
                website = ""
            address = node.get("address") or node.get("formatted_address") or ""
            phone = node.get("phone") or node.get("international_phone_number") or ""
            key = name.lower()
            if key not in seen:
                seen.add(key)
                leads.append(
                    RawLead(
                        business_name=name.strip(),
                        category=category or str(node.get("category") or ""),
                        city=city,
                        address=str(address),
                        phone=clean_phone(str(phone)),
                        website=str(website),
                        has_website=bool(website),
                        website_gaps=[] if website else ["no_website"],
                        maps_url=str(node.get("maps_url") or ""),
                        source="google_maps",
                        source_url=build_search_url(category, city),
                        raw={
                            "rating": node.get("rating"),
                            "reviews": node.get("reviews") or node.get("review_count"),
                            "domain": domain_of(str(website)),
                        },
                    )
                )
        for value in node.values():
            if isinstance(value, (list, dict)):
                walk(value)

    walk(payload)
    return leads
