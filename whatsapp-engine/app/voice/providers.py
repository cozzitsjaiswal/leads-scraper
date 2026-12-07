"""Pluggable speech providers.

Every provider implements the same tiny interface, so swapping Whisper for
Deepgram, or Edge-TTS for Piper, is a settings change. Providers that need a
local binary (whisper, piper) are used only when installed; otherwise the
browser handles audio and the server just relays text.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

import httpx

from ..config import get_settings

log = logging.getLogger("mediahouse.voice")


@dataclass
class Transcript:
    text: str
    provider: str
    confidence: float = 1.0


@dataclass
class AudioChunk:
    data: bytes
    mime: str = "audio/mpeg"
    provider: str = ""


class STTProvider:
    name = "base"

    async def transcribe(self, audio: bytes, *, mime: str = "audio/webm") -> Transcript:
        raise NotImplementedError


class BrowserSTT(STTProvider):
    """The browser's own speech recognition; the server receives text."""

    name = "browser"

    async def transcribe(self, audio: bytes, *, mime: str = "audio/webm") -> Transcript:
        return Transcript("", "browser", 0.0)


class WhisperSTT(STTProvider):
    """Local OpenAI Whisper CLI (free, offline once the model is downloaded)."""

    name = "whisper"

    def __init__(self, model: str | None = None):
        settings = get_settings()
        self.model = model or settings.whisper_model

    def available(self) -> bool:
        return shutil.which("whisper") is not None

    async def transcribe(self, audio: bytes, *, mime: str = "audio/webm") -> Transcript:
        if not self.available():
            log.warning("whisper binary not installed; returning empty transcript")
            return Transcript("", "whisper-unavailable", 0.0)

        suffix = ".webm" if "webm" in mime else ".wav"
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / f"input{suffix}"
            source.write_bytes(audio)
            process = await asyncio.create_subprocess_exec(
                "whisper",
                str(source),
                "--model",
                self.model,
                "--output_format",
                "txt",
                "--output_dir",
                tmp,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await process.wait()
            output = Path(tmp) / "input.txt"
            text = output.read_text(encoding="utf-8").strip() if output.exists() else ""
            return Transcript(text, "whisper", 0.9 if text else 0.0)


class DeepgramSTT(STTProvider):
    """Deepgram streaming STT (free tier key)."""

    name = "deepgram"

    async def transcribe(self, audio: bytes, *, mime: str = "audio/webm") -> Transcript:
        settings = get_settings()
        if not settings.deepgram_api_key:
            return Transcript("", "deepgram-unavailable", 0.0)
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.post(
                "https://api.deepgram.com/v1/listen?model=nova-2&language=hi-Latn",
                headers={
                    "Authorization": f"Token {settings.deepgram_api_key}",
                    "Content-Type": mime,
                },
                content=audio,
            )
            response.raise_for_status()
            data = response.json()
            alternatives = (
                data.get("results", {}).get("channels", [{}])[0].get("alternatives", [{}])
            )
            best = alternatives[0] if alternatives else {}
            return Transcript(
                best.get("transcript", ""), "deepgram", float(best.get("confidence", 0.0))
            )


class TTSProvider:
    name = "base"

    async def synthesize(self, text: str, *, language: str = "hinglish") -> AudioChunk:
        raise NotImplementedError


class BrowserTTS(TTSProvider):
    """Speech synthesis happens in the browser via the Web Speech API."""

    name = "browser"

    async def synthesize(self, text: str, *, language: str = "hinglish") -> AudioChunk:
        return AudioChunk(b"", "text/plain", "browser")


class EdgeTTS(TTSProvider):
    """Microsoft Edge neural voices via the free `edge-tts` package."""

    name = "edge"

    VOICES = {
        "hinglish": "en-IN-NeerjaNeural",
        "english": "en-IN-NeerjaNeural",
        "marathi": "mr-IN-AarohiNeural",
        "hindi": "hi-IN-SwaraNeural",
    }

    async def synthesize(self, text: str, *, language: str = "hinglish") -> AudioChunk:
        voice = self.VOICES.get(language, self.VOICES["hinglish"])
        try:
            process = await asyncio.create_subprocess_exec(
                "edge-tts",
                "--voice",
                voice,
                "--text",
                text,
                "--write-media",
                "-",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            stdout, _ = await process.communicate()
            if process.returncode == 0 and stdout:
                return AudioChunk(stdout, "audio/mpeg", "edge")
        except FileNotFoundError:
            log.warning("edge-tts not installed; browser will speak instead")
        return AudioChunk(b"", "text/plain", "browser")


class PiperTTS(TTSProvider):
    """Fully offline Piper voices: pipe text in, get WAV out."""

    name = "piper"

    async def synthesize(self, text: str, *, language: str = "hinglish") -> AudioChunk:
        binary = shutil.which("piper")
        if not binary:
            return AudioChunk(b"", "text/plain", "browser")
        process = await asyncio.create_subprocess_exec(
            binary,
            "--output-raw",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        stdout, _ = await process.communicate(text.encode("utf-8"))
        return AudioChunk(stdout or b"", "audio/wav", "piper")


def get_stt(provider: str | None = None) -> STTProvider:
    settings = get_settings()
    name = (provider or settings.stt_provider or "browser").lower()
    return {
        "whisper": WhisperSTT,
        "deepgram": DeepgramSTT,
        "browser": BrowserSTT,
    }.get(name, BrowserSTT)()


def get_tts(provider: str | None = None) -> TTSProvider:
    settings = get_settings()
    name = (provider or settings.tts_provider or "browser").lower()
    return {
        "edge": EdgeTTS,
        "piper": PiperTTS,
        "browser": BrowserTTS,
    }.get(name, BrowserTTS)()


def provider_status() -> dict:
    """What is actually usable on this machine right now."""
    settings = get_settings()
    return {
        "stt": {
            "configured": settings.stt_provider,
            "whisper_installed": shutil.which("whisper") is not None,
            "deepgram_key": bool(settings.deepgram_api_key),
            "browser": True,
        },
        "tts": {
            "configured": settings.tts_provider,
            "edge_installed": shutil.which("edge-tts") is not None,
            "piper_installed": shutil.which("piper") is not None,
            "browser": True,
        },
        "telephony": {
            "mode": settings.voice_mode,
            "sip_configured": bool(settings.sip_trunk_host),
        },
        "llm": {"provider": settings.llm_provider},
    }
