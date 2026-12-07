"""Natural-language commander: chat instruction -> ordered job graph."""

from __future__ import annotations

from app.services.commander import parse


def test_the_owners_headline_instruction_becomes_a_pipeline():
    plan = parse("Pune ke 50 interior designers nikalo, unhe personalized email bhejo, aur jo reply na karein unhe AI call lagao")

    assert plan.city == "Pune"
    assert plan.category == "interior designer"
    assert plan.limit == 50
    kinds = [job.kind for job in plan.jobs]
    assert kinds == ["scrape", "enrich", "email_campaign", "call_campaign"]

    call = plan.jobs[-1]
    assert call.payload["only_non_responders"] is True
    assert call.payload["city"] == "Pune"
    assert call.payload["category"] == "interior designer"
    assert call.payload["limit"] == 20


def test_scrape_payload_asks_for_free_sources_only():
    plan = parse("Nashik me 20 salons nikalo")
    scrape = plan.jobs[0]
    assert scrape.kind == "scrape"
    assert scrape.payload["city"] == "Nashik"
    assert scrape.payload["category"] == "salon"
    assert set(scrape.payload["sources"]).issubset({"osm", "justdial", "google_maps"})


def test_hindi_counting_words_are_understood():
    assert parse("Mumbai me pachas gyms nikalo").limit == 50
    assert parse("Pune me das photographers dhundo").limit == 10
    assert parse("Pune me sau boutiques lao").limit == 100


def test_medical_requests_are_refused_with_a_warning():
    plan = parse("Pune ke 50 doctors nikalo")
    assert plan.category == ""
    assert any("Medical" in warning for warning in plan.warnings)
    # The scrape still runs, so the owner can hunt a different category.
    assert plan.jobs[0].payload["category"] == "local business"


def test_website_and_follow_up_requests():
    assert [job.kind for job in parse("Pune ke 10 interior designers ke liye website banao").jobs] == [
        "scrape",
        "enrich",
        "generate_site",
    ]
    assert [job.kind for job in parse("follow up bhejo").jobs] == ["follow_up"]
    assert [job.kind for job in parse("inbox check karo").jobs] == ["inbox_sync"]


def test_unparseable_message_asks_for_clarity():
    plan = parse("hello kya haal hai")
    assert plan.jobs == []
    assert "samajh nahi" in plan.reply.lower()


def test_plan_serialises_for_the_api():
    data = parse("Pune ke 50 interior designers nikalo").as_dict()
    assert set(data) == {"command", "city", "category", "limit", "jobs", "warnings", "reply"}
    assert isinstance(data["jobs"], list)
    assert data["jobs"][0]["kind"] == "scrape"
