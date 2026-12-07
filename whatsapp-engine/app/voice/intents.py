"""Intent classification for Hinglish/English/Marathi phone replies.

Rule-based on purpose: it must run with zero latency, zero cost and zero
network, and it must be auditable. Patterns are ordered by severity so that a
"Do not call me" always beats an incidental "yes" in the same sentence.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum


class Intent(str, Enum):
    DO_NOT_CALL = "do_not_call"
    NOT_INTERESTED = "not_interested"
    ALREADY_HAS_WEBSITE = "already_has_website"
    NO_BUDGET = "no_budget"
    SEND_ON_WHATSAPP = "send_on_whatsapp"
    CALL_LATER = "call_later"
    BUSY = "busy"
    ASK_AI = "ask_ai"
    ASK_PRICE = "ask_price"
    INTERESTED = "interested"
    GREETING = "greeting"
    UNCLEAR = "unclear"


@dataclass
class Classified:
    intent: Intent
    confidence: float
    matched: str = ""
    callback_hint: str = ""

    @property
    def is_hangup(self) -> bool:
        return self.intent is Intent.DO_NOT_CALL


# Ordered: first match wins. Do-Not-Call is always checked first.
PATTERNS: list[tuple[Intent, float, tuple[str, ...]]] = [
    (
        Intent.DO_NOT_CALL,
        0.99,
        (
            r"\bdo not call\b",
            r"\bdon'?t call\b",
            r"\bnever call\b",
            r"\bstop calling\b",
            r"\bremove (?:my|this) number\b",
            r"\bnumber delete\b",
            r"\bmat call karo\b",
            r"\bcall mat karo\b",
            r"\bcall mat kijiye\b",
            r"\bphone mat karo\b",
            r"\bnumber hata\b",
            r"\bblock kar do\b",
            r"\bblock karo\b",
            r"\bunsubscribe\b",
            r"\bdo not disturb\b",
            r"\bdnd\b",
            r"\bphone karn?e ki zaroorat nahi\b",
            r"\bphone nahi chahiye\b",
            r"\bfon karu naka\b",
            r"\bphone karu nako\b",
        ),
    ),
    (
        Intent.NOT_INTERESTED,
        0.95,
        (
            r"\bnot interested\b",
            r"\bno interest\b",
            r"\bnot required\b",
            r"\bdon'?t need\b",
            r"\bno need\b",
            r"\bnot needed\b",
            r"\bno thanks?\b",
            r"\bnahi chahiye\b",
            r"\bzaroorat nahi\b",
            r"\binterest nahi\b",
            r"\bnako\b",
            r"\bnak[oa]s?\b",
            r"\bavashyak nahi\b",
            r"\bno no\b",
        ),
    ),
    (
        Intent.ALREADY_HAS_WEBSITE,
        0.9,
        (
            r"\balready have (?:a )?(?:web ?site|site)\b",
            r"\bwe have (?:a )?(?:web ?site|site)\b",
            r"\bmy (?:web ?site|site) (?:is|exists)\b",
            r"\bsite already\b",
            r"\bwebsite hai\b",
            r"\bwebsite already hai\b",
            r"\bsite hai\b",
            r"\bmeri site hai\b",
            r"\bwebsite ahe\b",
            r"\bsite ahe\b",
        ),
    ),
    (
        Intent.NO_BUDGET,
        0.88,
        (
            r"\bno budget\b",
            r"\bcan'?t afford\b",
            r"\btoo expensive\b",
            r"\bexpensive\b",
            r"\bno money\b",
            r"\bbudget nahi\b",
            r"\bpaisa nahi\b",
            r"\bpaise nahi\b",
            r"\bkharcha nahi\b",
            r"\bmehnga\b",
            r"\bmehenga\b",
            r"\bfree (?:mein|me) (?:karo|do)\b",
            r"\bmuft\b",
            r"\bpaisa nahi ahe\b",
        ),
    ),
    (
        Intent.SEND_ON_WHATSAPP,
        0.9,
        (
            r"\bwhats ?app\b",
            r"\bsend (?:it )?on whats ?app\b",
            r"\bwhatsapp par bhejo\b",
            r"\bwhatsapp pe bhejo\b",
            r"\bwhatsapp karo\b",
            r"\bwa par bhejo\b",
            r"\bwhatsapp var pathva\b",
            r"\bdetails bhejo\b",
        ),
    ),
    (
        Intent.CALL_LATER,
        0.85,
        (
            r"\bcall (?:me )?later\b",
            r"\bcall back\b",
            r"\blater call\b",
            r"\bafter some time\b",
            r"\btomorrow\b",
            r"\bnext week\b",
            r"\bafter \d+ (?:days?|hours?|minutes?)\b",
            r"\bbaad mein\b",
            r"\bbaad me\b",
            r"\bbad me\b",
            r"\bkal (?:call|baat)\b",
            r"\bkal karo\b",
            r"\bnantar\b",
            r"\bthodi der baad\b",
            r"\bshaam ko\b",
            r"\bsubah\b",
            r"\bevening\b",
            r"\bmorning\b",
        ),
    ),
    (
        Intent.BUSY,
        0.8,
        (
            r"\bbusy\b",
            r"\bin a meeting\b",
            r"\bdriving\b",
            r"\bcan'?t talk\b",
            r"\bnot a good time\b",
            r"\babhi busy\b",
            r"\bmeeting mein\b",
            r"\bgaadi chala raha\b",
            r"\bbaad mein baat\b",
            r"\bbusy ahe\b",
            r"\bclient ke saath\b",
        ),
    ),
    (
        Intent.ASK_AI,
        0.9,
        (
            r"\bare you (?:a )?(?:robot|bot|ai|machine|recording)\b",
            r"\bis this (?:a )?(?:robot|bot|ai|recording)\b",
            r"\bhuman ho\b",
            r"\binsaan ho\b",
            r"\baap robot\b",
            r"\brecording hai\b",
            r"\bautomated call\b",
            r"\bmachine ho\b",
        ),
    ),
    (
        Intent.ASK_PRICE,
        0.85,
        (
            r"\bhow much\b",
            r"\bprice\b",
            r"\bcost\b",
            r"\brates?\b",
            r"\bcharges?\b",
            r"\bkitna\b",
            r"\bkitne\b",
            r"\bkitna paisa\b",
            r"\bkimmat\b",
            r"\bquotation\b",
        ),
    ),
    (
        Intent.INTERESTED,
        0.9,
        (
            r"\byes\b",
            r"\binterested\b",
            r"\btell me more\b",
            r"\bsend (?:me )?(?:the )?(?:details|preview|link)\b",
            r"\bsounds good\b",
            r"\bgo ahead\b",
            r"\bok(?:ay)?\b",
            r"\bhaan\b",
            r"\bha\b",
            r"\bji haan\b",
            r"\btheek hai\b",
            r"\bthik hai\b",
            r"\bbhejo\b",
            r"\bbatao\b",
            r"\bchahiye\b",
            r"\binterested ahe\b",
            r"\bho\b",
        ),
    ),
    (
        Intent.GREETING,
        0.7,
        (
            r"\bhello\b",
            r"\bhi\b",
            r"\bnamaste\b",
            r"\bnamaskar\b",
            r"\bhaan boliye\b",
            r"\bboliye\b",
            r"\bspeaking\b",
            r"\bwho is this\b",
            r"\bkaun\b",
            r"\bkon\b",
        ),
    ),
]


def _normalise(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").lower()).strip()


def classify(text: str) -> Classified:
    """Map one caller utterance to an intent."""
    cleaned = _normalise(text)
    if not cleaned:
        return Classified(Intent.UNCLEAR, 0.0)

    for intent, confidence, patterns in PATTERNS:
        for pattern in patterns:
            match = re.search(pattern, cleaned)
            if match:
                return Classified(
                    intent,
                    confidence,
                    match.group(0),
                    callback_hint=_callback_hint(cleaned) if intent is Intent.CALL_LATER else "",
                )
    return Classified(Intent.UNCLEAR, 0.2)


def _callback_hint(text: str) -> str:
    """Extract a rough 'when' from a call-later reply."""
    for word in ("kal", "tomorrow", "shaam", "evening", "subah", "morning", "next week", "baad"):
        if word in text:
            return word
    match = re.search(r"after (\d+) (days?|hours?|minutes?)", text)
    if match:
        return f"{match.group(1)} {match.group(2)}"
    return ""
