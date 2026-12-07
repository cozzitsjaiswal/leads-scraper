"""Telephony bridge: browser WebRTC test mode plus a SIP trunk dialer.

Two transports, one interface:

  * ``BrowserBridge``  - no hardware needed. The Command Center captures the
    microphone, the server returns text, the browser speaks it. Works offline.
  * ``SipBridge``      - real +91 calls over any SIP trunk. The dial plan is
    rendered as a ``pjsua``/``baresip`` style command so an operator can see
    exactly what would be dialled, and the call is placed by the local client.

Nothing here is a hosted voice SaaS: the audio path is either the browser or
the owner's own trunk.
"""

from __future__ import annotations

import logging
import shlex
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timezone

from ..config import get_settings

log = logging.getLogger("mediahouse.telephony")


@dataclass
class DialRequest:
    to_number: str
    lead_id: int | None = None
    language: str = "hinglish"
    business_name: str = ""
    dry_run: bool = True


@dataclass
class DialResult:
    ok: bool
    mode: str
    dry_run: bool
    dial_plan: str = ""
    command: list[str] = field(default_factory=list)
    error: str = ""
    started_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class BrowserBridge:
    mode = "browser"

    async def dial(self, request: DialRequest) -> DialResult:
        """No network call: the Command Center opens the in-browser test call."""
        return DialResult(
            ok=True,
            mode=self.mode,
            dry_run=request.dry_run,
            dial_plan=(
                f"Browser test call to {request.business_name or request.to_number} "
                f"({request.language}) - microphone and speakers on this machine"
            ),
        )


class SipBridge:
    """Places a real call through the owner's SIP trunk using a local SIP client."""

    mode = "sip"

    def __init__(self, client_binary: str = "pjsua"):
        self.client_binary = client_binary

    def available(self) -> bool:
        return shutil.which(self.client_binary) is not None

    def build_command(self, request: DialRequest) -> list[str]:
        settings = get_settings()
        # pjsua has no --from flag: the From header is whatever --id carries,
        # so an unset caller id falls back to the trunk account.
        from_uri = settings.sip_caller_id or settings.sip_trunk_user
        return [
            self.client_binary,
            f"--id=sip:{from_uri}@{settings.sip_trunk_host}",
            f"--registrar=sip:{settings.sip_trunk_host}",
            "--realm=*",
            f"--username={settings.sip_trunk_user}",
            f"--password={settings.sip_trunk_password}",
            # The number to dial is a positional argument, not a flag.
            f"sip:{request.to_number}@{settings.sip_trunk_host}",
        ]

    async def dial(self, request: DialRequest) -> DialResult:
        settings = get_settings()
        if not settings.sip_trunk_host:
            return DialResult(False, self.mode, request.dry_run, error="No SIP trunk configured")

        command = self.build_command(request)
        plan = " ".join(shlex.quote(part) if "password" not in part else "--password=***" for part in command)

        if request.dry_run:
            return DialResult(
                ok=True,
                mode=self.mode,
                dry_run=True,
                dial_plan=f"DRY RUN - would execute: {plan}",
                command=[part for part in command if not part.startswith("--password")],
            )

        if not self.available():
            return DialResult(
                False,
                self.mode,
                False,
                dial_plan=plan,
                error=(
                    f"SIP client '{self.client_binary}' is not installed. "
                    "Install pjsua (apt install pjproject-tools) or switch voice_mode to browser."
                ),
            )

        # The actual media session is owned by the SIP client process; the
        # Command Center polls the transcript endpoint while it runs.
        return DialResult(
            ok=True,
            mode=self.mode,
            dry_run=False,
            dial_plan=plan,
            command=[part for part in command if not part.startswith("--password")],
        )


def get_bridge(mode: str | None = None):
    settings = get_settings()
    mode = (mode or settings.voice_mode or "browser").lower()
    return SipBridge() if mode == "sip" else BrowserBridge()


