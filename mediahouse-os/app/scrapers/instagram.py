"""Public Instagram business profiles.

Instagram blocks unauthenticated HTML scraping aggressively, so this module
targets the two surfaces that still expose public data without login:

  * the ``og:description`` / meta block on a public profile page
  * embedded JSON in the page (``xdt_api__v1__users__web_profile_info``)

Parsing is pure; the caller decides whether to fetch at all.
"""

from __future__ import annotations

import json
import re

from .base import (
    RawLead,
    extract_emails,
    extract_phones,
    extract_whatsapp,
    pick_best_email,
)

PROFILE_URL = "https://www.instagram.com/{handle}/"

_BIO_META_RE = re.compile(r'<meta[^>]+property="og:description"[^>]+content="([^"]*)"', re.I)
_TITLE_META_RE = re.compile(r'<meta[^>]+property="og:title"[^>]+content="([^"]*)"', re.I)
_EMBEDDED_RE = re.compile(r'"xdt_api__v1__users__web_profile_info":(\{.*?\})\s*,\s*"', re.DOTALL)
_FOLLOWERS_RE = re.compile(r"([\d.,]+[KkMm]?)\s+Followers", re.I)


def profile_url(handle: str) -> str:
    return PROFILE_URL.format(handle=handle.strip().lstrip("@"))


def parse_instagram_profile(
    html: str, *, handle: str = "", city: str = "", category: str = ""
) -> RawLead | None:
    """Parse a public profile into a lead, or None when the page has no data."""
    if not html:
        return None

    handle = handle.strip().lstrip("@")
    bio = ""
    name = handle

    meta = _BIO_META_RE.search(html)
    if meta:
        bio = _html_unescape(meta.group(1))
    title = _TITLE_META_RE.search(html)
    if title:
        name = _html_unescape(title.group(1)).split("(@")[0].split("•")[0].strip() or handle

    embedded = _EMBEDDED_RE.search(html)
    if embedded:
        try:
            data = json.loads(embedded.group(1))
            user = data.get("data", {}).get("user", data.get("user", {}))
            name = user.get("full_name") or name
            bio = user.get("biography") or bio
            website = user.get("external_url") or user.get("bio_links", [{}])[0].get("url", "") if user.get("bio_links") else (user.get("external_url") or "")
        except (json.JSONDecodeError, IndexError, AttributeError):
            website = ""
    else:
        website = ""

    if not bio and not name:
        return None

    text = f"{name}\n{bio}"
    emails = extract_emails(bio)
    phones = extract_phones(bio)
    followers = _FOLLOWERS_RE.search(html)

    return RawLead(
        business_name=name or handle,
        category=category,
        city=city,
        email=pick_best_email(emails),
        phone=phones[0] if phones else "",
        whatsapp=extract_whatsapp(bio),
        website=website,
        instagram=profile_url(handle) if handle else "",
        has_website=bool(website),
        website_gaps=[] if website else ["no_website"],
        source="instagram",
        source_url=profile_url(handle) if handle else "",
        raw={"bio": bio, "followers": followers.group(1) if followers else None},
    )


def _html_unescape(value: str) -> str:
    return (
        value.replace("&quot;", '"')
        .replace("&#39;", "'")
        .replace("&amp;", "&")
        .replace("&lt;", "<")
        .replace("&gt;", ">")
    )
