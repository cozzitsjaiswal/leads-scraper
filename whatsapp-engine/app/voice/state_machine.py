"""Hinglish sales conversation state machine for the AI calling assistant.

Deterministic and auditable: every branch is explicit, "do not call" ends the
call instantly and suppresses the number, and every turn can barge in.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum

from .intents import Intent, classify


class Stage(str, Enum):
    GREETING = "greeting"
    PITCH = "pitch"
    DISCOVERY = "discovery"
    CLOSE = "close"
    ENDED = "ended"


class CallOutcome(str, Enum):
    INTERESTED_SEND_PREVIEW = "interested_send_preview"
    CALLBACK_SCHEDULED = "callback_scheduled"
    NOT_INTERESTED = "not_interested"
    DO_NOT_CALL = "do_not_call"
    NO_ANSWER = "no_answer"
    VOICEMAIL = "voicemail"
    WRONG_NUMBER = "wrong_number"
    INCOMPLETE = "incomplete"


@dataclass
class Turn:
    role: str
    text: str
    stage: str = ""
    intent: str = ""
    at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def as_dict(self) -> dict:
        return {
            "role": self.role,
            "text": self.text,
            "stage": self.stage,
            "intent": self.intent,
            "at": self.at,
        }


SCRIPT: dict[str, dict[str, str]] = {
    "hinglish": {
        "greeting": (
            "Namaste! Main {agent} bol raha hoon {agency} se. Aapke business {business} ke baare mein "
            "ek minute baat kar sakta hoon? Bilkul free suggestion hai."
        ),
        "pitch": (
            "Dekhiye, maine aapka business online check kiya - {gap}. Isliye hum aapke liye ek FREE "
            "custom homepage bana kar de sakte hain, aapke business ke naam se. Charge kuch nahi."
        ),
        "discovery": "Bas ek chhoti baat - abhi customers aap tak kaise pahunchte hain, WhatsApp ya phone se?",
        "close": (
            "Main aapko WhatsApp par preview ka link bhej deta hoon {whatsapp} se. Aap dekh lijiye, "
            "pasand aaye to baat karenge. Theek hai?"
        ),
        "ai_answer": (
            "Haan, main AI assistant hoon {agency} ki taraf se - isliye main aapko exactly bata sakta hoon "
            "ki aapke liye kya ban sakta hai. Aap chahein to main abhi team se connect karwa doon?"
        ),
        "not_interested": "Bilkul samajh gaya. Koi baat nahi, main aapko disturb nahi karunga. All the best!",
        "already_has": (
            "Achha, badhiya! Agar aapki site mobile par slow hai ya WhatsApp booking nahi hai, to hum "
            "free audit bhej sakte hain - dekhna chahenge?"
        ),
        "no_budget": (
            "Samajh sakta hoon. Isliye preview bilkul free hai - koi payment nahi. Pasand aaye tabhi baat karenge."
        ),
        "whatsapp": "Bilkul, main abhi WhatsApp par details bhej deta hoon {whatsapp} se. Dhanyavaad!",
        "busy": "Koi baat nahi, main baad mein call kar leta hoon. Aapka din shubh ho!",
        "call_later": "Theek hai, main {when} call karunga. Dhanyavaad!",
        "do_not_call": (
            "Bilkul, main aapka number list se hata deta hoon. Aage kabhi call nahi aayega. "
            "Sorry for the trouble!"
        ),
        "price": (
            "Website {price} rupees se shuru hoti hai, aur preview pehle bilkul free. "
            "Pehle dekh lijiye, phir decide karein."
        ),
        "unclear": "Sorry, awaaz theek nahi aayi. Aap bata sakte hain - free website preview dekhna chahenge?",
        "hangup": "Dhanyavaad, aapka din shubh ho!",
    },
    "english": {
        "greeting": (
            "Hello! This is {agent} from {agency}. Do you have a minute to talk about your business {business}? "
            "It is a completely free suggestion."
        ),
        "pitch": (
            "I checked your business online - {gap}. So we can build you a FREE custom homepage in your "
            "business name. No charge at all."
        ),
        "discovery": "Quick question - how do customers currently reach you, WhatsApp or phone?",
        "close": (
            "I will send the preview link on WhatsApp from {whatsapp}. Have a look, and if you like it we can talk."
        ),
        "ai_answer": (
            "Yes, I am an AI assistant from {agency} - that is why I can tell you exactly what we can build "
            "for you. Would you like me to connect you with the team?"
        ),
        "not_interested": "Understood. No problem at all, I will not disturb you. All the best!",
        "already_has": (
            "Great! If your site is slow on mobile or has no WhatsApp booking, we can send a free audit - "
            "would you like to see it?"
        ),
        "no_budget": "I understand. That is why the preview is completely free - no payment needed.",
        "whatsapp": "Sure, I will send the details on WhatsApp right now from {whatsapp}. Thank you!",
        "busy": "No problem, I will call later. Have a good day!",
        "call_later": "Sure, I will call you {when}. Thank you!",
        "do_not_call": (
            "Absolutely, I am removing your number from our list. You will not be called again. "
            "Sorry for the trouble!"
        ),
        "price": (
            "Websites start at {price} rupees, and the preview is free first. See it, then decide."
        ),
        "unclear": "Sorry, I did not catch that. Would you like to see a free website preview?",
        "hangup": "Thank you, have a great day!",
    },
    "marathi": {
        "greeting": (
            "Namaskar! Mi {agent} bolat aahe {agency} madhun. Tumchya business {business} baddal "
            "ek minute bolu shakto ka? Bilkul free suggestion aahe."
        ),
        "pitch": (
            "Mi tumcha business online check kela - {gap}. Mhanun aamhi tumchya sathi FREE custom homepage "
            "banun deu shakto, tumchya business chya navane. Charge kahi nahi."
        ),
        "discovery": "Ek chhoti goshta - customers tumchya paryant kaise yetat, WhatsApp ki phone ne?",
        "close": (
            "Mi tumhala WhatsApp var preview link pathavto {whatsapp} madhun. Bagha, aavdale tar bolu."
        ),
        "ai_answer": (
            "Ho, mi AI assistant aahe {agency} kadun - mhanun mi tumhala exact sangu shakto ki tumchya "
            "sathi kay banu shakte. Team shi connect karu ka?"
        ),
        "not_interested": "Samajle. Kahi harkat nahi, mi tumhala disturb karnar nahi. All the best!",
        "already_has": (
            "Chan! Jar tumchi site mobile var slow asel kinva WhatsApp booking nahi asel, tar aamhi "
            "free audit pathvu shakto - baghaycha aahe ka?"
        ),
        "no_budget": "Samajto. Mhanun preview bilkul free aahe - payment nahi.",
        "whatsapp": "Nakki, mi aata WhatsApp var details pathavto {whatsapp} madhun. Dhanyavaad!",
        "busy": "Harkat nahi, mi nantar call karto. Tumcha divas changla javo!",
        "call_later": "Theek aahe, mi {when} call karto. Dhanyavaad!",
        "do_not_call": (
            "Nakki, mi tumcha number list madhun kadhun takto. Pudhe call nahi yeil. "
            "Sorry for the trouble!"
        ),
        "price": (
            "Website {price} rupayapasun suru hote, aani preview pahile bilkul free. Pahile bagha, mag theva."
        ),
        "unclear": "Sorry, awaaj theek aali nahi. Tumhala free website preview baghaycha aahe ka?",
        "hangup": "Dhanyavaad, tumcha divas changla javo!",
    },
}

GAP_PHRASES = {
    "hinglish": {
        "no_website": "aapki koi website hi nahi hai",
        "unreachable": "aapki website load nahi ho rahi",
        "not_mobile": "aapki website mobile par theek nahi khulti",
        "no_whatsapp_cta": "website par WhatsApp booking nahi hai",
        "outdated": "website ka design purana lagta hai",
        "slow_site": "website slow load hoti hai",
        "no_https": "website secure nahi hai",
    },
    "english": {
        "no_website": "your business has no website at all",
        "unreachable": "your website is not loading",
        "not_mobile": "your website does not work well on mobile",
        "no_whatsapp_cta": "there is no WhatsApp booking on your site",
        "outdated": "your website design looks outdated",
        "slow_site": "your website loads slowly",
        "no_https": "your website is not secure",
    },
    "marathi": {
        "no_website": "tumchi website hi nahi aahe",
        "unreachable": "tumchi website load hot nahi",
        "not_mobile": "tumchi website mobile var theek chalt nahi",
        "no_whatsapp_cta": "website var WhatsApp booking nahi aahe",
        "outdated": "website cha design juna vatat aahe",
        "slow_site": "website slow load hote",
        "no_https": "website secure nahi aahe",
    },
}

LANGUAGE_ALIASES = {
    "hinglish": "hinglish",
    "hi": "hinglish",
    "hindi": "hinglish",
    "en": "english",
    "english": "english",
    "mr": "marathi",
    "marathi": "marathi",
}


def normalize_language(value: str | None) -> str:
    return LANGUAGE_ALIASES.get((value or "").strip().lower(), "hinglish")


@dataclass
class ConversationResult:
    """What the transport layer should do next."""

    say: str
    stage: Stage
    done: bool = False
    outcome: CallOutcome | None = None
    objection: str = ""
    callback_in_hours: int | None = None
    send_whatsapp: bool = False
    opt_out: bool = False

    def as_dict(self) -> dict:
        return {
            "say": self.say,
            "stage": self.stage.value,
            "done": self.done,
            "outcome": self.outcome.value if self.outcome else None,
            "objection": self.objection,
            "callback_in_hours": self.callback_in_hours,
            "send_whatsapp": self.send_whatsapp,
            "opt_out": self.opt_out,
        }


class VoiceConversation:
    """One live call. Feed customer utterances, get the agent's next line."""

    def __init__(
        self,
        *,
        business_name: str,
        language: str = "hinglish",
        city: str = "",
        gaps: list[str] | None = None,
        agent_name: str = "Shubham",
        agency_name: str = "Media House",
        whatsapp: str = "+91 8208271038",
        price: int = 4999,
    ) -> None:
        self.business_name = business_name
        self.language = normalize_language(language)
        self.city = city
        self.gaps = gaps or []
        self.agent_name = agent_name
        self.agency_name = agency_name
        self.whatsapp = whatsapp
        self.price = price

        self.stage = Stage.GREETING
        self.turns: list[Turn] = []
        self.objections: list[str] = []
        self.outcome: CallOutcome = CallOutcome.INCOMPLETE
        self.callback_in_hours: int | None = None
        self.done = False
        self.opt_out = False
        self.answered_once = False

    # -- copy -------------------------------------------------------------
    def _line(self, key: str, **extra) -> str:
        template = SCRIPT[self.language].get(key, SCRIPT["hinglish"].get(key, ""))
        gap_key = self.gaps[0] if self.gaps else "no_website"
        gap = GAP_PHRASES[self.language].get(gap_key, GAP_PHRASES[self.language]["no_website"])
        values = {
            "agent": self.agent_name,
            "agency": self.agency_name,
            "business": self.business_name,
            "whatsapp": self.whatsapp,
            "price": str(self.price),
            "gap": gap,
            "when": extra.pop("when", "baad mein"),
            **extra,
        }
        return template.format(**values)

    def _say(self, text: str) -> str:
        self.turns.append(Turn(role="agent", text=text, stage=self.stage.value))
        return text

    # -- lifecycle --------------------------------------------------------
    def opening(self) -> ConversationResult:
        """First agent line; called when the call connects."""
        text = self._say(self._line("greeting"))
        return ConversationResult(say=text, stage=self.stage)

    def handle_customer(self, utterance: str) -> ConversationResult:
        """Process one customer turn (also used for barge-in interruptions)."""
        if self.done:
            return ConversationResult(say="", stage=Stage.ENDED, done=True, outcome=self.outcome)

        self.turns.append(Turn(role="customer", text=utterance))
        classified = classify(utterance)
        self.turns[-1].intent = classified.intent.value
        self.answered_once = True

        handler = {
            Intent.DO_NOT_CALL: self._do_not_call,
            Intent.NOT_INTERESTED: self._not_interested,
            Intent.ALREADY_HAS_WEBSITE: self._already_has,
            Intent.NO_BUDGET: self._no_budget,
            Intent.SEND_ON_WHATSAPP: self._whatsapp,
            Intent.CALL_LATER: self._call_later,
            Intent.BUSY: self._busy,
            Intent.ASK_AI: self._ask_ai,
            Intent.ASK_PRICE: self._price,
            Intent.INTERESTED: self._interested,
            Intent.GREETING: self._greeting,
            Intent.UNCLEAR: self._unclear,
        }.get(classified.intent, self._unclear)
        return handler(classified)

    def _finish(self, outcome: CallOutcome, line: str, *, opt_out: bool = False) -> ConversationResult:
        self.outcome = outcome
        self.done = True
        self.opt_out = opt_out
        self.stage = Stage.ENDED
        text = self._say(line)
        return ConversationResult(
            say=text,
            stage=Stage.ENDED,
            done=True,
            outcome=outcome,
            objection=self.objections[-1] if self.objections else "",
            callback_in_hours=self.callback_in_hours,
            opt_out=opt_out,
        )

    # -- intent handlers --------------------------------------------------
    def _do_not_call(self, _classified: Classified) -> ConversationResult:
        self.objections.append("do_not_call")
        return self._finish(CallOutcome.DO_NOT_CALL, self._line("do_not_call"), opt_out=True)

    def _not_interested(self, _classified: Classified) -> ConversationResult:
        self.objections.append("not_interested")
        return self._finish(CallOutcome.NOT_INTERESTED, self._line("not_interested"))

    def _already_has(self, _classified: Classified) -> ConversationResult:
        self.objections.append("already_has_website")
        self.stage = Stage.PITCH
        text = self._say(self._line("already_has"))
        return ConversationResult(say=text, stage=self.stage, objection="already_has_website")

    def _no_budget(self, _classified: Classified) -> ConversationResult:
        self.objections.append("no_budget")
        self.stage = Stage.CLOSE
        text = self._say(self._line("no_budget"))
        return ConversationResult(say=text, stage=self.stage, objection="no_budget")

    def _whatsapp(self, _classified: Classified) -> ConversationResult:
        self.objections.append("send_on_whatsapp")
        result = self._finish(CallOutcome.INTERESTED_SEND_PREVIEW, self._line("whatsapp"))
        result.send_whatsapp = True
        return result

    def _call_later(self, classified: Classified) -> ConversationResult:
        self.objections.append("call_later")
        self.callback_in_hours = 24 if any(
            word in (classified.callback_hint or "") for word in ("kal", "tomorrow", "next week")
        ) else 4
        when = classified.callback_hint or ("kal" if self.callback_in_hours == 24 else "thodi der baad")
        return self._finish(CallOutcome.CALLBACK_SCHEDULED, self._line("call_later", when=when))

    def _busy(self, _classified: Classified) -> ConversationResult:
        self.objections.append("busy")
        self.callback_in_hours = 3
        return self._finish(CallOutcome.CALLBACK_SCHEDULED, self._line("busy"))

    def _ask_ai(self, _classified: Classified) -> ConversationResult:
        self.objections.append("asked_if_ai")
        self.stage = Stage.CLOSE
        text = self._say(self._line("ai_answer"))
        return ConversationResult(say=text, stage=self.stage, objection="asked_if_ai")

    def _price(self, _classified: Classified) -> ConversationResult:
        self.objections.append("asked_price")
        self.stage = Stage.CLOSE
        text = self._say(self._line("price"))
        return ConversationResult(say=text, stage=self.stage, objection="asked_price")

    def _interested(self, _classified: Classified) -> ConversationResult:
        if self.stage is Stage.GREETING:
            self.stage = Stage.PITCH
            text = self._say(self._line("pitch"))
            return ConversationResult(say=text, stage=self.stage)
        if self.stage is Stage.PITCH:
            self.stage = Stage.DISCOVERY
            text = self._say(self._line("discovery"))
            return ConversationResult(say=text, stage=self.stage)
        result = self._finish(CallOutcome.INTERESTED_SEND_PREVIEW, self._line("close"))
        result.send_whatsapp = True
        return result

    def _greeting(self, _classified: Classified) -> ConversationResult:
        if self.stage is Stage.GREETING:
            self.stage = Stage.PITCH
            text = self._say(self._line("pitch"))
            return ConversationResult(say=text, stage=self.stage)
        return self._unclear(_classified)

    def _unclear(self, _classified: Classified) -> ConversationResult:
        text = self._say(self._line("unclear"))
        return ConversationResult(say=text, stage=self.stage)

    # -- ending -----------------------------------------------------------
    def hangup(self) -> ConversationResult:
        """Caller hung up or the line dropped."""
        if not self.done:
            self.done = True
            self.stage = Stage.ENDED
            if self.outcome is CallOutcome.INCOMPLETE:
                self.outcome = CallOutcome.INCOMPLETE
            return ConversationResult(
                say="",
                stage=Stage.ENDED,
                done=True,
                outcome=self.outcome,
                objection=self.objections[-1] if self.objections else "",
            )
        return ConversationResult(say="", stage=Stage.ENDED, done=True, outcome=self.outcome)

    def transcript(self) -> list[dict]:
        return [turn.as_dict() for turn in self.turns]

    def summary(self) -> dict:
        return {
            "business_name": self.business_name,
            "language": self.language,
            "outcome": self.outcome.value,
            "objection": self.objections[-1] if self.objections else "",
            "objections": self.objections,
            "turns": len(self.turns),
            "callback_in_hours": self.callback_in_hours,
            "opt_out": self.opt_out,
        }
