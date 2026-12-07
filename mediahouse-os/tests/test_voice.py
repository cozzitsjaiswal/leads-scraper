"""Voice engine: intent precedence, Hinglish/Marathi copy and call outcomes."""

from __future__ import annotations

from app.models import CallLog, Lead
from app.voice.intents import Intent, classify
from app.voice.session import SESSIONS, finish_session, open_session
from app.voice.state_machine import Stage, VoiceConversation, normalize_language


def test_do_not_call_beats_an_incidental_yes():
    classified = classify("haan par mujhe call mat karo")
    assert classified.intent is Intent.DO_NOT_CALL


def test_not_interested_and_hindi_variants():
    assert classify("not interested, thanks").intent is Intent.NOT_INTERESTED
    assert classify("nahi chahiye bhai").intent is Intent.NOT_INTERESTED
    assert classify("mala nako").intent is Intent.NOT_INTERESTED


def test_intents_for_objections():
    assert classify("I already have a website").intent is Intent.ALREADY_HAS_WEBSITE
    assert classify("kaafi mehnga hai").intent is Intent.NO_BUDGET
    assert classify("WhatsApp par bhejo").intent is Intent.SEND_ON_WHATSAPP
    assert classify("are you a robot?").intent is Intent.ASK_AI
    assert classify("kitna paisa lagega?").intent is Intent.ASK_PRICE
    assert classify("kal call karo").intent is Intent.CALL_LATER
    assert classify("abhi busy hoon").intent is Intent.BUSY
    assert classify("ok theek hai").intent is Intent.INTERESTED
    assert classify("") .intent is Intent.UNCLEAR


def test_language_aliases():
    assert normalize_language("hi") == "hinglish"
    assert normalize_language("English") == "english"
    assert normalize_language("mr") == "marathi"
    assert normalize_language("klingon") == "hinglish"


def test_opening_greets_with_business_and_agency():
    call = VoiceConversation(business_name="Studio Nine Interiors")
    result = call.opening()
    assert result.stage is Stage.GREETING
    assert "Studio Nine Interiors" in result.say
    assert "Media House" in result.say


def test_do_not_call_ends_the_call_and_flags_opt_out():
    call = VoiceConversation(business_name="Studio Nine Interiors")
    call.opening()
    result = call.handle_customer("call mat karo, number hata do")
    assert result.done is True
    assert result.outcome.value == "do_not_call"
    assert result.opt_out is True
    assert call.done is True


def test_interested_walks_greeting_to_pitch_to_close():
    call = VoiceConversation(business_name="Studio Nine Interiors", gaps=["no_whatsapp_cta"])
    call.opening()
    first = call.handle_customer("haan boliye")
    assert first.stage is Stage.PITCH
    assert "WhatsApp booking" in first.say

    second = call.handle_customer("haan")
    assert second.stage is Stage.DISCOVERY

    third = call.handle_customer("theek hai")
    # The close line is where the owner's WhatsApp hand-off is quoted.
    assert "8208271038" in third.say.replace(" ", "")
    assert third.done is True
    assert third.outcome.value == "interested_send_preview"
    assert third.send_whatsapp is True


def test_call_later_schedules_a_callback():
    call = VoiceConversation(business_name="Studio Nine Interiors")
    call.opening()
    result = call.handle_customer("kal call karo")
    assert result.outcome.value == "callback_scheduled"
    assert result.callback_in_hours == 24


def test_english_and_marathi_scripts_are_used():
    english = VoiceConversation(business_name="Studio Nine", language="english")
    assert english.opening().say.startswith("Hello!")
    marathi = VoiceConversation(business_name="Studio Nine", language="mr")
    assert "Namaskar" in marathi.opening().say or "नमस्कार" in marathi.opening().say


def test_transcript_and_summary_capture_the_call():
    call = VoiceConversation(business_name="Studio Nine Interiors")
    call.opening()
    call.handle_customer("nahi chahiye")
    transcript = call.transcript()
    assert transcript[0]["role"] == "agent"
    assert transcript[1]["role"] == "customer"
    assert transcript[1]["intent"] == "not_interested"
    summary = call.summary()
    assert summary["business_name"] == "Studio Nine Interiors"
    assert summary["outcome"] == "not_interested"


def test_session_persists_log_and_suppresses_on_do_not_call(db):
    lead = Lead(business_name="Studio Nine Interiors", phone="9822012345", city="Pune")
    db.add(lead)
    db.flush()

    session = open_session(lead)
    assert session.id in SESSIONS
    session.conversation.opening()
    session.conversation.handle_customer("do not call me")

    log = finish_session(db, session)

    assert isinstance(log, CallLog)
    assert log.outcome == "do_not_call"
    assert log.dry_run is True
    assert log.to_number == "9822012345"
    assert "do_not_call" in log.transcript
    assert session.id not in SESSIONS
    assert lead.do_not_call is True


def test_session_marks_interested_lead(db):
    lead = Lead(business_name="Studio Nine Interiors", phone="9822012345", city="Pune")
    db.add(lead)
    db.flush()

    session = open_session(lead)
    session.conversation.opening()
    session.conversation.handle_customer("haan")
    session.conversation.handle_customer("haan")
    session.conversation.handle_customer("theek hai")
    finish_session(db, session)

    assert lead.status == "interested"
