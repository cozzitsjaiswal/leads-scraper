"""LLM adapter: one interface, pluggable free backends.

Provider order is configured, never hardcoded to a paid service:
  - offline : deterministic heuristics, always available, no network
  - ollama  : local model on 127.0.0.1
  - gemini  : free-tier Google AI Studio key
  - groq    : free-tier Groq key

The offline provider is the fallback whenever a network provider fails, so the
platform never stops working because a key expired.
"""

from __future__ import annotations

import json
import logging
import re

import httpx

from ..config import get_settings

log = logging.getLogger("mediahouse.llm")


class LLMResult:
    def __init__(self, text: str, provider: str, model: str = "", fallback: bool = False):
        self.text = text
        self.provider = provider
        self.model = model
        self.fallback = fallback

    def as_dict(self) -> dict:
        return {
            "text": self.text,
            "provider": self.provider,
            "model": self.model,
            "fallback": self.fallback,
        }


class LLMAdapter:
    def __init__(self, provider: str | None = None, model: str | None = None):
        settings = get_settings()
        self.provider = (provider or settings.llm_provider or "offline").lower()
        self.model = model or settings.llm_model

    # -- public ------------------------------------------------------------
    async def complete(
        self,
        prompt: str,
        *,
        system: str = "",
        offline_fallback: str = "",
        max_tokens: int = 600,
        temperature: float = 0.6,
    ) -> LLMResult:
        try:
            if self.provider == "ollama":
                return await self._ollama(prompt, system, max_tokens, temperature)
            if self.provider == "gemini":
                return await self._gemini(prompt, system, max_tokens, temperature)
            if self.provider == "groq":
                return await self._groq(prompt, system, max_tokens, temperature)
        except Exception as exc:  # noqa: BLE001 - any backend failure falls back
            log.warning("LLM provider %s failed: %s", self.provider, exc)
            return LLMResult(offline_fallback, "offline", self.model, fallback=True)
        return LLMResult(offline_fallback, "offline", self.model, fallback=True)

    async def complete_json(self, prompt: str, *, system: str = "", default: dict | None = None) -> dict:
        result = await self.complete(prompt, system=system, offline_fallback="", max_tokens=800, temperature=0.2)
        parsed = extract_json(result.text)
        return parsed if parsed is not None else (default or {})

    # -- providers ---------------------------------------------------------
    async def _ollama(self, prompt: str, system: str, max_tokens: int, temperature: float) -> LLMResult:
        settings = get_settings()
        async with httpx.AsyncClient(timeout=settings.llm_timeout_seconds) as client:
            response = await client.post(
                f"{settings.ollama_base_url.rstrip('/')}/api/generate",
                json={
                    "model": self.model,
                    "prompt": prompt,
                    "system": system,
                    "stream": False,
                    "options": {"temperature": temperature, "num_predict": max_tokens},
                },
            )
            response.raise_for_status()
            data = response.json()
            return LLMResult(data.get("response", "").strip(), "ollama", self.model)

    async def _gemini(self, prompt: str, system: str, max_tokens: int, temperature: float) -> LLMResult:
        settings = get_settings()
        if not settings.gemini_api_key:
            raise RuntimeError("GEMINI_API_KEY is not set")
        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.model}:generateContent?key={settings.gemini_api_key}"
        )
        async with httpx.AsyncClient(timeout=settings.llm_timeout_seconds) as client:
            response = await client.post(
                url,
                json={
                    "systemInstruction": {"parts": [{"text": system}]} if system else None,
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {
                        "temperature": temperature,
                        "maxOutputTokens": max_tokens,
                    },
                },
            )
            response.raise_for_status()
            data = response.json()
            parts = data["candidates"][0]["content"]["parts"]
            return LLMResult("".join(part.get("text", "") for part in parts).strip(), "gemini", self.model)

    async def _groq(self, prompt: str, system: str, max_tokens: int, temperature: float) -> LLMResult:
        settings = get_settings()
        if not settings.groq_api_key:
            raise RuntimeError("GROQ_API_KEY is not set")
        async with httpx.AsyncClient(timeout=settings.llm_timeout_seconds) as client:
            response = await client.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={"Authorization": f"Bearer {settings.groq_api_key}"},
                json={
                    "model": self.model,
                    "messages": (
                        ([{"role": "system", "content": system}] if system else [])
                        + [{"role": "user", "content": prompt}]
                    ),
                    "temperature": temperature,
                    "max_tokens": max_tokens,
                },
            )
            response.raise_for_status()
            data = response.json()
            return LLMResult(
                data["choices"][0]["message"]["content"].strip(), "groq", self.model
            )


def extract_json(text: str) -> dict | None:
    """Pull the first JSON object out of an LLM reply."""
    if not text:
        return None
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    candidate = fenced.group(1) if fenced else None
    if candidate is None:
        start, end = text.find("{"), text.rfind("}")
        candidate = text[start : end + 1] if start != -1 and end > start else None
    if candidate is None:
        return None
    try:
        parsed = json.loads(candidate)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None
