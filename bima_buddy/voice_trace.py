"""Voice trace: logs the timing of each live voice turn, for the barge-in test.

An ADK plugin on the voice agent. For every live event it writes one JSON line
to stdout, which Cloud Run sends to Cloud Logging as `jsonPayload`:

    speech_start   Gemini Live's voice detection: the caller started speaking
    speech_end     ... and stopped (needs explicit_vad_signal, set in main.py)
    heard          what the caller said, as a label (input transcription)
    audio_start    Buddy started speaking (first audio chunk of a turn)
    interrupted    Gemini Live's voice detection heard the caller over Buddy
    turn_end       Buddy's turn finished or was cut off
    tool           Buddy called a tool

No words are logged: what the caller said is reduced on the server to a
label ("question", "interruption", "other"), and what Buddy said to one
flag (did the reply talk about room rent or days?). The session ID and
timestamps tie the lines together.

scripts/bargein_from_logs.py reads these lines back and fills
tests/manual/bargein_log.csv, so nobody has to time the trials by hand.
"""

import json
import re

from google.adk.agents.invocation_context import InvocationContext
from google.adk.events import Event
from google.adk.plugins.base_plugin import BasePlugin

# The test's long question (cashless vs reimbursement), in the scripts Gemini
# Live may write it in: Roman, Devanagari, Bengali.
# Word stems, because Gemini Live spells the same word several ways
# (रीइंबर्समेंट, रीइम्बर्समेंट, रिम्बर्समेंट ...).
QUESTION_WORDS = (
    "cash", "reimburs", "कैश", "रीइं", "रीइम", "रिइम", "रिम्ब", "रीम्ब",
    "ক্যাশ", "রিইম", "রিম্ব", "রীইম",
)
# The test's interruption ("stop! the private room is 6,000, how much do we pay?").
INTERRUPTION_WORDS = (
    "room", "rukiye", "thamun", "6000", "6,000", "six thousand", "hazaar", "hajar", "private",
    "रूम", "रुक", "प्राइव", "प्राईव", "हज़ार", "हजार", "छह", "६०००",
    "রুম", "থাম", "প্রাইভ", "হাজার", "ছয়", "৬০০০",
)
# A reply that took up the interruption talks about the room, rent or days.
ROOM_REPLY_WORDS = (
    "room", "rent", "days", "estimate", "6,000", "6000",
    "रूम", "कमरा", "कमरे", "किराया", "रेंट", "दिन", "अनुमान", "हज़ार", "हजार",
    "রুম", "ঘর", "ভাড়া", "দিন", "আনুমানিক", "হাজার",
)


def _has_any(text: str, words: tuple[str, ...]) -> bool:
    lowered = text.lower()
    return any(re.search(re.escape(w), lowered) for w in words)


def label_heard(text: str) -> str:
    """What the caller said, as a label: interruption, question or other."""
    if _has_any(text, INTERRUPTION_WORDS):
        return "interruption"
    if _has_any(text, QUESTION_WORDS):
        return "question"
    return "other"


def mentions_room(text: str) -> bool:
    """True if Buddy's reply talks about room rent, days or an estimate."""
    return _has_any(text, ROOM_REPLY_WORDS)


def script_of(text: str) -> str:
    if re.search(r"[ঀ-৿]", text):
        return "bengali"
    if re.search(r"[ऀ-ॿ]", text):
        return "devanagari"
    return "latin"


class VoiceTracePlugin(BasePlugin):
    """Logs voice turn timing for the barge-in test; never changes an event."""

    def __init__(self, emit=print) -> None:
        super().__init__(name="voice_trace")
        self._emit = emit
        self._heard: dict[str, str] = {}  # session -> caller's words so far (this utterance)
        self._said: dict[str, str] = {}  # session -> Buddy's words so far (this turn)
        self._speaking: dict[str, bool] = {}  # session -> audio already started this turn

    def _log(self, session: str, kind: str, t: float, **fields) -> None:
        line = {"voice_trace": kind, "session": session, "t": round(t, 3)} | fields
        self._emit(json.dumps(line, ensure_ascii=False), flush=True)

    async def on_event_callback(self, *, invocation_context: InvocationContext, event: Event) -> Event | None:
        try:
            self._trace(invocation_context.session.id, event)
        except Exception:  # tracing must never break a call
            pass
        return None

    def _trace(self, session: str, event: Event) -> None:
        t = event.timestamp
        if event.voice_activity and event.voice_activity.voice_activity_type:
            kind = event.voice_activity.voice_activity_type.value  # ACTIVITY_START / ACTIVITY_END
            if kind in ("ACTIVITY_START", "ACTIVITY_END"):
                self._log(session, "speech_start" if kind == "ACTIVITY_START" else "speech_end", t,
                          audio_offset=event.voice_activity.audio_offset)
        if event.input_transcription and event.input_transcription.text:
            heard = self._heard.get(session, "") + event.input_transcription.text
            finished = bool(event.input_transcription.finished)
            self._log(session, "heard", t, label=label_heard(heard), finished=finished,
                      script=script_of(heard), words=len(heard.split()))
            self._heard[session] = "" if finished else heard

        if event.output_transcription and event.output_transcription.text:
            self._said[session] = self._said.get(session, "") + event.output_transcription.text

        parts = event.content.parts if event.content and event.content.parts else []
        if event.author != "user" and not self._speaking.get(session):
            if any(p.inline_data and (p.inline_data.mime_type or "").startswith("audio") for p in parts):
                self._speaking[session] = True
                self._log(session, "audio_start", t)
        for part in parts:
            if part.function_call:
                self._log(session, "tool", t, name=part.function_call.name)

        if event.interrupted:
            self._log(session, "interrupted", t)
        if event.interrupted or event.turn_complete:
            said = self._said.pop(session, "")
            if said or self._speaking.get(session):
                self._log(session, "turn_end", t, interrupted=bool(event.interrupted),
                          mentions_room=mentions_room(said), words=len(said.split()))
            self._speaking[session] = False
