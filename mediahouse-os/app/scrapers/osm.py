"""OpenStreetMap (Nominatim) source: the always-free, no-key fallback.

Google Maps and the directories rate-limit or block datacenter IPs. OSM does
not, so a run always has at least one working source. OSM rarely has emails,
but it reliably has business names, categories, addresses and sometimes phone
numbers - enough for the calling engine and the preview-site offer.
"""

from __future__ import annotations

import json
from urllib.parse import quote_plus

from .base import RawLead, clean_phone, extract_emails, extract_whatsapp, pick_best_email

OSM_SEARCH_URL = "https://nominatim.openstreetmap.org/search?q={query}&format=jsonv2&addressdetails=1&extratags=1&limit=40&countrycodes=in"

def build_osm_url(category: str, city: str) -> str:
    return OSM_SEARCH_URL.format(query=quote_plus(f"{category} in {city}"))


def parse_osm_places(payload: list[dict] | str, *, category: str = "", city: str = "") -> list[RawLead]:
    """Parse a Nominatim ``/search`` JSON response."""
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except json.JSONDecodeError:
            return []
    if not isinstance(payload, list):
        return []

    leads: list[RawLead] = []
    for place in payload:
        if not isinstance(place, dict):
            continue
        tags = place.get("extratags") or {}
        address = place.get("address") or {}
        name = (place.get("name") or place.get("display_name", "").split(",")[0] or "").strip()
        if not name:
            continue

        website = tags.get("website") or tags.get("contact:website") or ""
        emails = extract_emails(tags.get("email") or tags.get("contact:email") or "")
        phone = clean_phone(
            tags.get("phone") or tags.get("contact:phone") or tags.get("mobile") or ""
        )
        area = address.get("suburb") or address.get("neighbourhood") or address.get("city_district") or ""
        town = address.get("city") or address.get("town") or address.get("village") or city

        leads.append(
            RawLead(
                business_name=name,
                category=category or place.get("type") or place.get("category") or "",
                city=town,
                area=area,
                address=place.get("display_name", ""),
                email=pick_best_email(emails),
                phone=phone,
                whatsapp=extract_whatsapp(website),
                website=website,
                has_website=bool(website),
                website_gaps=[] if website else ["no_website"],
                maps_url=f"https://www.openstreetmap.org/{place.get('osm_type', 'node')}/{place.get('osm_id', '')}",
                source="openstreetmap",
                source_url=build_osm_url(category, city),
                raw={"tags": tags, "lat": place.get("lat"), "lon": place.get("lon")},
            )
        )
    return leads
