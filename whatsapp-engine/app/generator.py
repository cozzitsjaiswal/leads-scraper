"""Human-sounding message generation.

Two rules drive the copy:

1. It must read like Shubham typed it on his phone. That means one specific
   observation, no bullet points, no buzzwords, no emoji walls, at most four
   short lines, and no exclamation marks stacked on each other.
2. Every message must be unique enough that Meta's similarity filters and a
   human reader both see a personal message, not a blast. The offline
   templates are deliberately many and varied because the default
   configuration has no LLM: if the fallback were one fixed string, the very
   first live campaign would be a copy-paste blast.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from .config import get_settings
from .models import Language, Lead

log = logging.getLogger("wa.generator")

MAX_LINES = 4


@dataclass
class Generated:
    body: str
    language: str
    provider: str


# --- Templates ---------------------------------------------------------------
# Written as a person would text, in Roman script. Marathi leans on
# Devanagari-free romanisation because that is what people actually type.

HINGLISH_OPEN = [
    "{name} se baat kar raha hoon",
    "Main Shubham, {agency} se",
    "Shubham yahan, {agency}",
    "Main Shubham hoon",
]

HINGLISH_OBSERVE = [
    "aapki site mobile par thodi slow khulti hai",
    "aapki website par WhatsApp button nahi mila",
    "aapki site ka look kaafi purana lag raha hai",
    "aapki website par enquiry form nahi hai",
    "Google par aapki site ki description missing hai",
    "aapki site load hone mein time leti hai",
]

HINGLISH_ASK = [
    "Ek free homepage preview bana doon aapke business ke naam se? Bilkul free, koi obligation nahi.",
    "Aapke liye ek free homepage preview bana sakta hoon - dekhna chahenge?",
    "Free preview bana ke bhejun? Aapke business ke hisaab se, charge kuch nahi.",
    "Chahein to aapke business ka ek free homepage preview bana ke dikha doon?",
]

MARATHI_OPEN = [
    "Mi Shubham, {agency} madhun",
    "Shubham ithe, {agency}",
    "Mi Shubham boltoy",
]

MARATHI_OBSERVE = [
    "tumchi website mobile var thodi slow ughadte",
    "tumchya website var WhatsApp button disat nahi",
    "tumchi site khup juni disate",
    "tumchya site var enquiry form nahi aahe",
]

MARATHI_ASK = [
    "Tumchya business sathi ek free homepage preview banavun pathavoo ka? Bilkul free.",
    "Free preview banavun dakhavoo ka? Koi charge nahi.",
    "Tumchya business cha ek free homepage preview banavlay, baghaych aahe ka?",
]

ENGLISH_OPEN = [
    "This is Shubham from {agency}",
    "Shubham here, {agency}",
    "I'm Shubham, I run {agency}",
]

ENGLISH_OBSERVE = [
    "your site takes a while to load on mobile",
    "there's no WhatsApp button on your website",
    "your website design looks a few years old",
    "your site has no enquiry form",
    "your Google listing is missing a description",
]

ENGLISH_ASK = [
    "Would you like a free homepage preview built for your business? No cost, no obligation.",
    "I could put together a free homepage preview for you - want to see it?",
    "Shall I build a free preview so you can see how it could look?",
]

LANGUAGE_PACKS = {
    Language.HINGLISH.value: (HINGLISH_OPEN, HINGLISH_OBSERVE, HINGLISH_ASK),
    Language.MARATHI.value: (MARATHI_OPEN, MARATHI_OBSERVE, MARATHI_ASK),
    Language.ENGLISH.value: (ENGLISH_OPEN, ENGLISH_OBSERVE, ENGLISH_ASK),
}

FOLLOW_UP = {
    Language.HINGLISH.value: "Sir, pichli message ka reply nahi mila. Preview taiyaar hai, dekhna chahenge? Agar interested nahi hain to bata dijiye, main dobara message nahi karunga.",
    Language.MARATHI.value: "Sir, majhya previous message la reply nahi milala. Preview tayar aahe, baghaych aahe ka? Interested nahi asal tar sanga, mi punha message karnar nahi.",
    Language.ENGLISH.value: "Just following up on my last message - the preview is ready if you'd like to see it. If it's not relevant, tell me and I won't message again.",
}


def detect_language(lead: Lead) -> str:
    """Honour the lead's tag, otherwise fall back to the configured default."""
    value = (lead.language or "").strip().lower()
    if value in LANGUAGE_PACKS:
        return value
    return get_settings().default_language


def _pick(options: list[str], seed: int, salt: int) -> str:
    """Deterministic but well-spread choice, so regenerating a draft is stable."""
    if not options:
        return ""
    return options[(seed * 31 + salt * 7) % len(options)]


def _clean(text: str) -> str:
    text = re.sub(r"[ \t]+", " ", text or "").strip()
    # Collapse the double exclamation marks that make copy read as spam.
    text = re.sub(r"!{2,}", "!", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text


def _observation(lead: Lead, pack: tuple[list[str], list[str], list[str]], seed: int) -> str:
    """Prefer the founder's own observation; fall back to a template."""
    if lead.observation_gap:
        return _clean(lead.observation_gap.rstrip("."))
    return _pick(pack[1], seed, 2)


def offline_message(lead: Lead, *, is_follow_up: bool = False) -> Generated:
    settings = get_settings()
    language = detect_language(lead)

    if is_follow_up:
        body = FOLLOW_UP[language]
        return Generated(_clean(body), language, "offline")

    pack = LANGUAGE_PACKS[language]
    seed = abs(hash((lead.phone or lead.business_name or "x"))) % 10_000
    opener = _pick(pack[0], seed, 1).format(name="Shubham", agency=settings.agency_name)
    observation = _observation(lead, pack, seed)
    ask = _pick(pack[2], seed, 3)

    business = (lead.business_name or "").strip()
    if business:
        body = f"{opener}. {business} ke baare mein dekha - {observation}. {ask}"
        if language == Language.MARATHI.value:
            body = f"{opener}. {business} baddal pahile - {observation}. {ask}"
        elif language == Language.ENGLISH.value:
            body = f"{opener}. I noticed {observation} for {business}. {ask}"
    else:
        body = f"{opener}. {observation}. {ask}"

    return Generated(_clean(body), language, "offline")


def _enforce_shape(body: str) -> str:
    """Keep every generated message short: spam filters and humans both care."""
    body = _clean(body)
    body = body.replace("**", "").replace("__", "")
    lines = [line.strip() for line in body.splitlines() if line.strip()]
    if len(lines) > MAX_LINES:
        lines = lines[:MAX_LINES]
    text = "\n".join(lines)
    if len(text) > 600:
        text = text[:597].rstrip() + "..."
    return text


async def generate_message(
    lead: Lead, *, is_follow_up: bool = False, adapter=None
) -> Generated:
    """Compose one message: LLM when configured and healthy, template otherwise."""
    fallback = offline_message(lead, is_follow_up=is_follow_up)
    adapter = adapter or LLMAdapter()
    if adapter.provider == "offline":
        return fallback

    settings = get_settings()
    language = detect_language(lead)
    instruction = {
        Language.HINGLISH.value: "Write in natural Hinglish (Hindi in Roman script mixed with English), the way a person texts.",
        Language.MARATHI.value: "Write in natural Marathi (Roman script is fine), respectful 'aap' form.",
        Language.ENGLISH.value: "Write in crisp, plain Indian English.",
    }[language]

    prompt = (
        f"{instruction}\n"
        "You are Shubham, who builds websites for small businesses in Maharashtra.\n"
        f"Business: {lead.business_name}. City: {lead.city or 'Pune'}. Type: {lead.category or 'local business'}.\n"
        f"One real observation about them: {lead.observation_gap or 'their site is dated and slow on mobile'}.\n"
        f"{'This is a single polite follow-up to an unanswered message.' if is_follow_up else 'This is the first message.'}\n"
        "Write 2 to 4 short lines. Mention the observation naturally and ask if they want a free "
        "homepage preview. No emojis, no hashtags, no links, no bullet points, no hard selling, "
        "no 'Dear Sir/Madam', no all-caps. Sound like a real person, not a marketer. "
        "Return only the message text."
    )
    result = await adapter.complete(prompt, offline_fallback=fallback.body)
    body = _enforce_shape(result or fallback.body)
    return Generated(body, language, adapter.provider)


# --- LLM adapters ------------------------------------------------------------


class LLMAdapter:
    """Thin async wrapper over Ollama / Gemini / Groq. Never raises."""

    def __init__(self, provider: str | None = None):
        settings = get_settings()
        self.provider = (provider or settings.llm_provider or "offline").lower()

    def _available(self) -> bool:
        settings = get_settings()
        if self.provider == "offline":
            return False
        if self.provider == "gemini":
            return bool(settings.gemini_api_key)
        if self.provider == "groq":
            return bool(settings.groq_api_key)
        if self.provider == "ollama":
            return bool(settings.ollama_base_url)
        return False

    async def complete(self, prompt: str, *, offline_fallback: str = "") -> str:
        if not self._available():
            return offline_fallback
        try:
            if self.provider == "ollama":
                return await self._ollama(prompt, offline_fallback)
            if self.provider == "gemini":
                return await self._gemini(prompt, offline_fallback)
            if self.provider == "groq":
                return await self._groq(prompt, offline_fallback)
        except Exception as exc:  # noqa: BLE001 - copy must never block a send
            log.warning("llm provider %s failed: %s", self.provider, exc)
        return offline_fallback

    async def _ollama(self, prompt: str, fallback: str) -> str:
        import httpx

        settings = get_settings()
        async with httpx.AsyncClient(timeout=settings.llm_timeout_seconds) as client:
            response = await client.post(
                f"{settings.ollama_base_url.rstrip('/')}/api/generate",
                json={"model": settings.llm_model, "prompt": prompt, "stream": False},
            )
            response.raise_for_status()
            return (response.json().get("response") or "").strip() or fallback

    async def _gemini(self, prompt: str, fallback: str) -> str:
        import httpx

        settings = get_settings()
        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{settings.llm_model}:generateContent"
        )
        async with httpx.AsyncClient(timeout=settings.llm_timeout_seconds) as client:
            response = await client.post(
                url,
                params={"key": settings.gemini_api_key},
                json={"contents": [{"parts": [{"text": prompt}]}]},
            )
            response.raise_for_status()
            data = response.json()
            parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
            return "".join(part.get("text", "") for part in parts).strip() or fallback

    async def _groq(self, prompt: str, fallback: str) -> str:
        import httpx

        settings = get_settings()
        async with httpx.AsyncClient(timeout=settings.llm_timeout_seconds) as client:
            response = await client.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={"Authorization": f"Bearer {settings.groq_api_key}"},
                json={
                    "model": settings.llm_model or "llama-3.1-8b-instant",
                    "messages": [{"role": "user", "content": prompt}],
                    "max_tokens": 300,
                },
            )
            response.raise_for_status()
            data = response.json()
            return (
                data.get("choices", [{}])[0].get("message", {}).get("content", "").strip()
                or fallback
            )
