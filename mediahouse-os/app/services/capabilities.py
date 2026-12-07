"""What this machine can actually run.

The Settings panel lets the owner pick a voice mode, an LLM and speech
providers. Some of those choices need a local binary or an API key. Saving a
choice the machine cannot run used to succeed silently and then fail later at
call time, so every choice is checked here first and refused with a reason the
panel can show.
"""

from __future__ import annotations

import shutil

from ..config import Settings

# Free providers that need a key before they can answer at all.
LLM_KEYS = {
    "gemini": "gemini_api_key",
    "groq": "groq_api_key",
}

# Providers that shell out to a local binary.
STT_BINARIES = {"whisper": "whisper"}
TTS_BINARIES = {"edge": "edge-tts", "piper": "piper"}


def _binary(name: str) -> str | None:
    return shutil.which(name)


def unavailable_reason(key: str, value: str, settings: Settings) -> str | None:
    """Return why ``key=value`` cannot run here, or None when it can."""

    if key == "voice_mode":
        # The SIP bridge exists but no code path places a real call yet: the
        # media session would have to be owned by the external client. Until
        # that is wired, refuse the choice instead of letting the panel claim
        # a mode that silently does nothing.
        if value == "sip":
            return (
                "Live calling is not connected yet; calls run in the browser"
                " test mode. A SIP trunk alone is not enough."
            )
        if value != "browser":
            return f"Unknown voice mode '{value}'."
        return None

    if key == "llm_provider":
        if value == "offline":
            return None
        if value == "ollama":
            if not settings.ollama_base_url:
                return "Ollama needs OLLAMA_BASE_URL."
            return None
        if value in LLM_KEYS:
            if not getattr(settings, LLM_KEYS[value]):
                return (
                    f"{value.title()} needs {LLM_KEYS[value].upper()} in .env;"
                    " no key is configured."
                )
            return None
        return f"Unknown LLM provider '{value}'."

    if key == "stt_provider":
        if value == "browser":
            return None
        if value == "deepgram":
            if not settings.deepgram_api_key:
                return "Deepgram needs DEEPGRAM_API_KEY in .env; no key is configured."
            return None
        binary = STT_BINARIES.get(value)
        if binary is None:
            return f"Unknown STT provider '{value}'."
        if _binary(binary) is None:
            return f"'{binary}' is not installed on this machine."
        return None

    if key == "tts_provider":
        if value == "browser":
            return None
        binary = TTS_BINARIES.get(value)
        if binary is None:
            return f"Unknown TTS provider '{value}'."
        if _binary(binary) is None:
            return f"'{binary}' is not installed on this machine."
        return None

    return None


def fallback_for(key: str) -> str:
    """The always-available choice for a key (browser/offline)."""

    return "offline" if key == "llm_provider" else "browser"
