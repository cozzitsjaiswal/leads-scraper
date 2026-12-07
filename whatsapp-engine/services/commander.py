"""Natural-language commander: Hinglish/English chat -> job graph.

The owner types "Pune ke 50 interior designers nikalo, email bhejo, aur jo
reply na karein unhe call lagao". This module turns that into an ordered list
of jobs. It is rule-based so it works offline, instantly, and predictably; an
LLM is only consulted for genuinely ambiguous phrasing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

CITY_WORDS = (
    "pune", "mumbai", "nashik", "nagpur", "kolhapur", "thane", "aurangabad",
    "delhi", "noida", "gurugram", "gurgaon", "jaipur", "lucknow", "indore",
    "bhopal", "chandigarh", "ahmedabad", "surat", "hyderabad", "bengaluru",
    "bangalore", "chennai", "kolkata", "goa", "nanded", "amravati", "solapur",
)

CATEGORY_SYNONYMS = {
    "interior designer": ("interior designer", "interior designers", "interior", "interiors", "interior design"),
    "architect": ("architect", "architects", "architecture"),
    "photographer": ("photographer", "photographers", "photography"),
    "boutique": ("boutique", "boutiques", "clothing store", "fashion designer"),
    "salon": ("salon", "salons", "parlour", "parlor", "beauty parlour", "spa"),
    "gym": ("gym", "gyms", "fitness", "fitness centre", "fitness center"),
    "real estate": ("real estate", "property dealer", "property", "broker", "realtor"),
    "restaurant": ("restaurant", "restaurants", "cafe", "hotel", "dhaba"),
    "event planner": ("event planner", "wedding planner", "event management"),
    "travel": ("travel agency", "travel agent", "tour operator"),
    "car workshop": ("car workshop", "garage", "car service", "mechanic"),
    "dentist": ("dentist", "dental", "clinic", "doctor", "hospital"),
}

SCRAPE_WORDS = ("nikalo", "nikaalo", "find", "scrape", "dhundo", "dhoondo", "search", "list", "laao", "lao", "collect", "get")
EMAIL_WORDS = ("email", "mail", "e-mail", "mailer", "inbox bhejo")
CALL_WORDS = ("call", "phone", "call lagao", "ring", "dial", "call karo")
SITE_WORDS = ("website", "site", "preview", "homepage", "page banao", "site banao")
FOLLOWUP_WORDS = ("follow up", "followup", "reminder", "dobara bhejo", "follow-up")
REPLY_WORDS = ("reply", "replies", "jawab", "inbox check", "bounce")


@dataclass
class PlannedJob:
    kind: str
    payload: dict = field(default_factory=dict)
    note: str = ""


@dataclass
class Plan:
    command: str
    city: str = ""
    category: str = ""
    limit: int = 50
    jobs: list[PlannedJob] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    reply: str = ""

    def as_dict(self) -> dict:
        return {
            "command": self.command,
            "city": self.city,
            "category": self.category,
            "limit": self.limit,
            "jobs": [{"kind": job.kind, "payload": job.payload, "note": job.note} for job in self.jobs],
            "warnings": self.warnings,
            "reply": self.reply,
        }


def _find_city(text: str) -> str:
    for city in CITY_WORDS:
        if re.search(rf"\b{re.escape(city)}\b", text):
            return city.title()
    return ""


def _find_category(text: str) -> str:
    for canonical, synonyms in CATEGORY_SYNONYMS.items():
        for synonym in synonyms:
            # Allow a plural suffix: "doctor" also matches "doctors".
            if re.search(rf"\b{re.escape(synonym)}(?:s|es)?\b", text):
                return canonical
    return ""


def _find_limit(text: str, default: int = 50) -> int:
    match = re.search(r"\b(\d{1,4})\b", text)
    if match:
        value = int(match.group(1))
        if 1 <= value <= 2000:
            return value
    words = {
        "ek": 1, "one": 1, "do": 2, "two": 2, "paanch": 5, "five": 5, "das": 10,
        "ten": 10, "bees": 20, "twenty": 20, "pachas": 50, "fifty": 50,
        "sau": 100, "hundred": 100,
    }
    for word, value in words.items():
        if re.search(rf"\b{word}\b", text):
            return value
    return default


def parse(command: str) -> Plan:
    """Turn one chat message into an ordered job plan."""
    text = re.sub(r"\s+", " ", (command or "").lower()).strip()
    plan = Plan(command=command or "", limit=_find_limit(text))

    plan.city = _find_city(text)
    plan.category = _find_category(text)
    if plan.category == "dentist":
        plan.category = ""
        plan.warnings.append(
            "Medical businesses (clinics, doctors, hospitals) are permanently excluded by policy."
        )

    wants_scrape = any(word in text for word in SCRAPE_WORDS) or bool(plan.category)
    wants_email = any(word in text for word in EMAIL_WORDS)
    wants_call = any(word in text for word in CALL_WORDS)
    wants_site = any(word in text for word in SITE_WORDS)
    wants_followup = any(word in text for word in FOLLOWUP_WORDS)
    wants_replies = any(word in text for word in REPLY_WORDS) and not wants_email

    # "jo reply na karein unhe call lagao" -> call only non-responders.
    non_responders = bool(re.search(r"(reply na|no reply|reply nahi|not replied|no response)", text))

    if wants_scrape:
        plan.jobs.append(
            PlannedJob(
                "scrape",
                {
                    "category": plan.category or "local business",
                    "city": plan.city or "",
                    "limit": plan.limit,
                    "sources": ["osm", "justdial", "google_maps"],
                },
                f"Find up to {plan.limit} {plan.category or 'businesses'} in {plan.city or 'your city'}",
            )
        )
        plan.jobs.append(PlannedJob("enrich", {"limit": min(plan.limit, 25)}, "Audit websites and score leads"))

    if wants_site:
        plan.jobs.append(
            PlannedJob(
                "generate_site",
                {"limit": min(plan.limit, 10), "city": plan.city, "category": plan.category},
                "Build free preview sites",
            )
        )

    if wants_email:
        plan.jobs.append(
            PlannedJob(
                "email_campaign",
                {"limit": min(plan.limit, 40), "city": plan.city, "category": plan.category},
                "Send personalized emails (DRY_RUN unless switched live)",
            )
        )

    if wants_call:
        plan.jobs.append(
            PlannedJob(
                "call_campaign",
                {
                    "limit": min(plan.limit, 20),
                    "city": plan.city,
                    "category": plan.category,
                    "only_non_responders": non_responders,
                },
                "AI calls to non-responders" if non_responders else "AI calls",
            )
        )

    if wants_followup:
        plan.jobs.append(PlannedJob("follow_up", {"limit": min(plan.limit, 40)}, "Run due follow-ups"))

    if wants_replies:
        plan.jobs.append(PlannedJob("inbox_sync", {}, "Check inbox for replies and bounces"))

    if not plan.jobs:
        plan.reply = (
            "Main samajh nahi paaya. Aise likhiye: 'Pune ke 50 interior designers nikalo, "
            "email bhejo, aur jo reply na karein unhe call lagao'."
        )
        return plan

    steps = " -> ".join(job.kind.replace("_", " ") for job in plan.jobs)
    plan.reply = f"Theek hai. Plan: {steps}."
    if plan.city:
        plan.reply += f" City: {plan.city}."
    if plan.category:
        plan.reply += f" Category: {plan.category}."
    return plan
