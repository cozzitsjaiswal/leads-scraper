"""Website factory: trilingual preview, WhatsApp CTA and disk output."""

from __future__ import annotations

from app.models import Lead
from app.services.site_factory import (
    CATEGORY_COPY,
    SiteSpec,
    render_site,
    slugify,
    spec_from_lead,
    write_site,
)


def test_slugify_is_url_safe_and_city_qualified():
    assert slugify("Studio Nine Interiors", "Pune") == "studio-nine-interiors-pune"
    assert slugify("Sharma & Sons!!", "") == "sharma-sons"
    assert slugify("", "") == "client"


def test_render_contains_trilingual_switcher_and_whatsapp_cta():
    spec = SiteSpec(
        business_name="Studio Nine Interiors",
        category="interior_designer",
        city="Pune",
        phone="9822012345",
        whatsapp="9822012345",
        tagline="Interiors that feel like home",
        services=list(CATEGORY_COPY["interior_designer"]["services"]),
    )
    page = render_site(spec)

    assert page.startswith("<!DOCTYPE html>")
    assert "Studio Nine Interiors" in page
    assert "wa.me/919822012345" in page
    assert "tel:9822012345" in page
    # Language switcher with all three locales.
    for lang in ('data-lang="en"', 'data-lang="hi"', 'data-lang="mr"'):
        assert lang in page
    # All three languages ship with every service, so the switcher can swap
    # the service grid without a page reload.
    assert "मॉड्यूलर किचन" in page
    assert "मॉड्युलर किचन" in page
    assert "Modular Kitchens" in page
    assert page.rstrip().endswith("</html>")


def test_render_escapes_untrusted_business_names():
    spec = SiteSpec(business_name='<img src=x onerror="alert(1)">', phone="9822012345")
    page = render_site(spec)
    assert "<img src=x" not in page
    assert "&lt;img src=x" in page


def test_whatsapp_number_is_normalised_to_country_code():
    spec = SiteSpec(business_name="Studio Nine", phone="09822012345")
    page = render_site(spec)
    assert "wa.me/919822012345" in page


def test_spec_from_lead_picks_the_category_copy_and_language():
    lead = Lead(
        business_name="Studio Nine Interiors",
        category="interior designer",
        city="Pune",
        phone="9822012345",
        language="marathi",
    )
    spec = spec_from_lead(lead)
    assert spec.category == "interior_designer"
    assert spec.primary_language == "mr"
    assert spec.tagline == "घरासारखे वाटणारे इंटीरियर"
    assert len(spec.services) == 4


def test_spec_from_lead_falls_back_for_unknown_category():
    lead = Lead(business_name="Random Works", category="weird thing", language="en")
    spec = spec_from_lead(lead)
    assert spec.tagline == "Trusted by customers in your city"
    assert spec.services


def test_write_site_creates_the_preview_file(tmp_path):
    spec = SiteSpec(business_name="Studio Nine Interiors", city="Pune", phone="9822012345")
    slug, path = write_site(spec, tmp_path)

    assert slug == "studio-nine-interiors-pune"
    written = tmp_path / "previews" / slug / "index.html"
    assert written.exists()
    assert written.read_text(encoding="utf-8") == render_site(spec)
    assert path == str(written)
