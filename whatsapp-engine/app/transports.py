"""WhatsApp transport adapters.

The interface is intentionally tiny (``send`` plus webhook parsing): the
guardrails live in one place and every adapter sits *behind* them, so a new
adapter cannot accidentally bypass pacing or caps.

``LiveTransport`` is the only path that transmits, and it refuses to construct
itself unless the selected provider is fully configured. That is what makes
"dry run by default" a property of the code rather than a promise in a README.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
from dataclasses import dataclass, field
from typing import Protocol

import httpx

from .config import get_settings
from .safety import normalize_phone

log = logging.getLogger("wa.transport")


@dataclass
class SendOutcome:
    ok: bool
    provider_id: str = ""
    error: str = ""
    simulated: bool = False
    detail: dict = field(default_factory=dict)


class WhatsAppAdapter(Protocol):
    name: str
    live: bool

    async def send(self, phone: str, body: str) -> SendOutcome: ...


class DryRunWhatsAppAdapter:
    """Records what would have been sent, transmits nothing.

    It still exercises the whole pipeline (rendering, pacing, caps, ledger), so
    the dry run is a real rehearsal rather than a stub.
    """

    name = "dry_run"
    live = False

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    async def send(self, phone: str, body: str) -> SendOutcome:
        self.sent.append((phone, body))
        log.info("[dry-run] would message %s: %s", phone, body[:60].replace("\n", " "))
        return SendOutcome(
            ok=True,
            provider_id=f"dry-run-{len(self.sent)}",
            simulated=True,
            detail={"chars": len(body)},
        )


class MetaCloudWhatsAppAdapter:
    """Official Meta WhatsApp Cloud API.

    Sends a plain text message inside the 24-hour customer service window; a
    cold contact outside that window needs an approved template, which the
    engine reports instead of pretending the send worked.
    """

    name = "meta_cloud"
    live = True

    def __init__(self, *, phone_number_id: str, access_token: str, api_base: str) -> None:
        if not phone_number_id or not access_token:
            raise ValueError("Meta Cloud API needs META_PHONE_NUMBER_ID and META_ACCESS_TOKEN")
        self.phone_number_id = phone_number_id
        self.access_token = access_token
        self.api_base = api_base.rstrip("/")

    async def send(self, phone: str, body: str) -> SendOutcome:
        e164 = f"+91{normalize_phone(phone)}"
        url = f"{self.api_base}/{self.phone_number_id}/messages"
        payload = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": e164,
            "type": "text",
            "text": {"preview_url": False, "body": body},
        }
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                response = await client.post(
                    url,
                    json=payload,
                    headers={"Authorization": f"Bearer {self.access_token}"},
                )
        except httpx.HTTPError as exc:
            return SendOutcome(ok=False, error=f"network: {exc}")

        if response.status_code >= 400:
            # Meta returns a useful error object; keep it for the UI.
            try:
                detail = response.json().get("error", {})
            except ValueError:
                detail = {"raw": response.text[:300]}
            message = detail.get("message") or response.text[:300]
            code = detail.get("code")
            hint = ""
            if code == 131047:
                hint = " (outside the 24h window: an approved template is required)"
            return SendOutcome(ok=False, error=f"{response.status_code}: {message}{hint}")

        data = response.json()
        messages = data.get("messages") or [{}]
        return SendOutcome(
            ok=True,
            provider_id=messages[0].get("id", ""),
            detail={"status": "accepted"},
        )


class LocalSessionAdapter:
    """Bridge to a self-hosted WhatsApp Web session daemon.

    Deliberately provider-agnostic: it POSTs ``{"to", "body"}`` to a local
    bridge and expects ``{"ok": true, "id": "..."}`` back. The same pacing,
    warm-up and suppression rules apply because it is reached through the same
    dispatch function.
    """

    name = "local_session"
    live = True

    def __init__(self, *, webhook_url: str, shared_secret: str) -> None:
        if not webhook_url:
            raise ValueError("LOCAL_SESSION_ADAPTER needs LOCAL_SESSION_WEBHOOK_URL")
        self.webhook_url = webhook_url
        self.shared_secret = shared_secret

    async def send(self, phone: str, body: str) -> SendOutcome:
        headers = {"Content-Type": "application/json"}
        if self.shared_secret:
            headers["X-Bridge-Secret"] = self.shared_secret
        try:
            async with httpx.AsyncClient(timeout=25.0) as client:
                response = await client.post(
                    self.webhook_url,
                    json={"to": f"+91{normalize_phone(phone)}", "body": body},
                    headers=headers,
                )
        except httpx.HTTPError as exc:
            return SendOutcome(ok=False, error=f"bridge unreachable: {exc}")

        if response.status_code >= 400:
            return SendOutcome(ok=False, error=f"{response.status_code}: {response.text[:300]}")
        try:
            data = response.json()
        except ValueError:
            return SendOutcome(ok=True, provider_id="", detail={"raw": response.text[:200]})
        if not data.get("ok", True):
            return SendOutcome(ok=False, error=str(data.get("error") or "bridge refused the send"))
        return SendOutcome(ok=True, provider_id=str(data.get("id", "")))


def build_live_adapter() -> WhatsAppAdapter:
    """Construct the configured live adapter, or raise with the missing piece."""
    settings = get_settings()
    if settings.transport == "local_session":
        return LocalSessionAdapter(
            webhook_url=settings.local_session_webhook_url,
            shared_secret=settings.local_session_shared_secret,
        )
    return MetaCloudWhatsAppAdapter(
        phone_number_id=settings.meta_phone_number_id,
        access_token=settings.meta_access_token,
        api_base=settings.meta_api_base,
    )


def get_adapter(*, force_dry_run: bool = False) -> WhatsAppAdapter:
    """The adapter for the current mode.

    ``force_dry_run`` is used by previews and tests; it always wins so nothing
    can transmit by accident.
    """
    settings = get_settings()
    if force_dry_run or not settings.live:
        return DryRunWhatsAppAdapter()
    return build_live_adapter()


def transport_status() -> dict:
    """What the UI shows so the founder knows whether live sending can work."""
    settings = get_settings()
    problems: list[str] = []
    if settings.transport == "meta_cloud":
        if not settings.meta_phone_number_id:
            problems.append("META_PHONE_NUMBER_ID is empty")
        if not settings.meta_access_token:
            problems.append("META_ACCESS_TOKEN is empty")
        if not settings.meta_webhook_secret:
            problems.append("META_WEBHOOK_SECRET is empty (incoming webhooks will be refused)")
    else:
        if not settings.local_session_webhook_url:
            problems.append("LOCAL_SESSION_WEBHOOK_URL is empty")
    return {
        "transport": settings.transport,
        "mode": settings.send_mode,
        "live": settings.live and not problems,
        "ready_for_live": not problems,
        "problems": problems,
    }


# --- Webhook signature verification -----------------------------------------


def verify_signature(raw_body: bytes, signature_header: str | None, secret: str) -> bool:
    """Constant-time check of Meta's ``X-Hub-Signature-256``.

    An empty secret refuses everything: an unsigned request must never be
    trusted, and failing open here would let anyone inject messages.
    """
    if not secret or not signature_header:
        return False
    if not signature_header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    provided = signature_header.split("=", 1)[1].strip()
    return hmac.compare_digest(expected, provided)
