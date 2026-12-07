"""Parser tests: every source is a pure function over HTML/JSON."""

from __future__ import annotations

import json

from app.scrapers import directories, google_maps, osm, website
from app.scrapers.base import (
    clean_phone,
    domain_of,
    extract_emails,
    extract_phones,
    extract_socials,
    extract_whatsapp,
    is_role_address,
    pick_best_email,
)


def test_clean_phone_normalises_indian_mobiles():
    assert clean_phone("+91 98220 12345") == "9822012345"
    assert clean_phone("09822012345") == "9822012345"
    assert clean_phone("020 2553 1234") == ""  # landline is not a mobile
    assert clean_phone("") == ""


def test_extract_emails_skips_assets_and_disposables():
    html = """
    <a href="mailto:owner@studio.in">mail</a>
    <img src="logo@2x.png">
    <span>info@studio.in</span>
    <span>bob@mailinator.com</span>
    """
    found = extract_emails(html)
    assert "owner@studio.in" in found
    assert "info@studio.in" in found
    assert "bob@mailinator.com" not in found
    assert not any(item.endswith(".png") for item in found)


def test_pick_best_email_prefers_named_owner():
    assert pick_best_email(["info@x.in", "ravi@x.in"]) == "ravi@x.in"
    assert pick_best_email(["info@x.in"]) == "info@x.in"
    assert pick_best_email([]) == ""
    assert is_role_address("contact@x.in") is True
    assert is_role_address("priya.sharma@x.in") is False


def test_extract_phones_and_whatsapp():
    html = '<a href="tel:+919812345678">call</a> <a href="https://wa.me/919812345678">wa</a>'
    assert extract_phones(html) == ["9812345678"]
    assert extract_whatsapp(html) == "9812345678"


def test_extract_socials():
    instagram, facebook = extract_socials(
        '<a href="https://instagram.com/studio_9">ig</a>'
        '<a href="https://facebook.com/studio9pune">fb</a>'
    )
    assert instagram == "https://instagram.com/studio_9"
    assert facebook == "https://facebook.com/studio9pune"


def test_domain_of_strips_scheme_and_www():
    assert domain_of("https://www.studio9.in/about") == "studio9.in"
    assert domain_of("studio9.in") == "studio9.in"
    assert domain_of("") == ""


def test_osm_parses_nominatim_payload():
    payload = [
        {
            "name": "Studio Nine Interiors",
            "display_name": "Studio Nine, Kothrud, Pune",
            "type": "shop",
            "lat": "18.5",
            "lon": "73.8",
            "address": {"suburb": "Kothrud", "city": "Pune"},
            "extratags": {"phone": "+91 98220 12345", "website": "https://studio9.in"},
        },
        {"name": "", "display_name": ""},
    ]
    leads = osm.parse_osm_places(json.dumps(payload), category="interior designer", city="Pune")
    assert len(leads) == 1
    lead = leads[0]
    assert lead.business_name == "Studio Nine Interiors"
    assert lead.phone == "9822012345"
    assert lead.city == "Pune"
    assert lead.area == "Kothrud"
    assert lead.has_website is True
    assert lead.website_gaps == []


def test_osm_marks_missing_website_as_gap():
    payload = [{"name": "No Site Co", "display_name": "No Site Co, Pune", "address": {}}]
    leads = osm.parse_osm_places(payload, category="gym", city="Pune")
    assert leads[0].website_gaps == ["no_website"]
    assert leads[0].has_website is False


def test_google_maps_dom_parses_place_cards():
    html = """
    <div class="section-result">
      <a href="/maps/place/Studio+Nine/data=abc" aria-label="Studio Nine Interiors"></a>
      <span>4.8 ★ (214)</span>
      <span>+91 98220 12345</span>
    </div>
    """
    leads = google_maps.parse_maps_dom(html, category="interior designer", city="Pune")
    assert len(leads) == 1
    assert leads[0].business_name == "Studio Nine Interiors"
    assert leads[0].phone == "9822012345"
    assert leads[0].maps_url.startswith("https://www.google.com/maps/place/")
    assert leads[0].raw["rating"] == 4.8
    assert leads[0].raw["reviews"] == 214


def test_google_maps_embedded_payload():
    payload = [
        [
            {
                "name": "Pune Interio",
                "address": "Baner, Pune",
                "website": "https://puneinterio.in",
                "phone": "+91 90000 11111",
            }
        ]
    ]
    html = f"<script>window.APP_INITIALIZATION_STATE={json.dumps(payload)};</script>"
    leads = google_maps.parse_maps_embedded(html, category="interior designer", city="Pune")
    assert leads[0].business_name == "Pune Interio"
    assert leads[0].website == "https://puneinterio.in"


def test_directory_parses_listing_card():
    html = """
    <div class="resultbox">
      <a class="jdName" href="#">Design Studio Pune</a>
      <p>Shop 4, FC Road, Pune</p>
      <span>9822012345</span>
      <a href="https://designstudiopune.in">Website</a>
    </div>
    """
    leads = directories.parse_directory(html, directory="justdial", category="interior designer", city="Pune")
    assert len(leads) == 1
    lead = leads[0]
    assert lead.business_name == "Design Studio Pune"
    assert lead.phone == "9822012345"
    assert lead.website == "https://designstudiopune.in"
    assert lead.source == "justdial"


def test_directory_json_payload():
    payload = {"results": [{"company_name": "Shree Modular", "phone": "9822011111", "city": "Pune"}]}
    leads = directories.parse_listing_json(payload, directory="indiamart", category="interior designer")
    assert leads[0].business_name == "Shree Modular"
    assert leads[0].website_gaps == ["no_website"]


def test_website_audit_detects_gaps():
    html = """
    <html><head><title>Old Site</title></head>
    <body><p>&copy; 2015 Old Site</p><img src="a.jpg"></body></html>
    """
    audit = website.analyse_website(html, url="http://oldsite.in")
    assert audit.reachable is True
    assert audit.mobile_friendly is False
    assert audit.https is False
    assert "no_https" in audit.gaps
    assert "not_mobile" in audit.gaps
    assert "outdated" in audit.gaps
    assert "no_meta" in audit.gaps


def test_website_audit_clean_site_has_few_gaps():
    html = """
    <html><head>
      <title>Modern Studio</title>
      <meta name="viewport" content="width=device-width">
      <meta name="description" content="Interior design in Pune">
    </head><body>
      <a href="https://wa.me/919822012345">WhatsApp</a>
      <form><input name="email"></form>
      <p>&copy; 2026</p>
    </body></html>
    """
    audit = website.analyse_website(html, url="https://modern.in")
    assert audit.gaps == []
    assert audit.mobile_friendly and audit.https and audit.has_whatsapp_cta


def test_website_audit_extracts_contacts_and_merges_pages():
    home = website.analyse_website(
        '<html><head><meta name="viewport" content="width=device-width"></head>'
        '<body><a href="tel:9822012345">call</a></body></html>',
        url="https://studio.in",
    )
    contact = website.analyse_website(
        '<html><body><a href="mailto:ravi@studio.in">mail</a>'
        '<a href="https://wa.me/919822012345">wa</a></body></html>',
        url="https://studio.in/contact",
    )
    merged = website.merge_audits([home, contact])
    assert "ravi@studio.in" in merged.emails
    assert merged.phones == ["9822012345"]
    assert merged.whatsapp == "9822012345"
    assert merged.pages_crawled == 2


def test_contact_pages_are_bounded():
    urls = website.contact_pages("studio.in", max_pages=3)
    assert len(urls) == 3
    assert urls[0] == "https://studio.in"
    assert all(url.startswith("https://studio.in") for url in urls)
