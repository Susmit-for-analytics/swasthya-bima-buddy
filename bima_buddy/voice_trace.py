"""Voice trace: logs the timing of each live voice turn (latency and barge-in).

An ADK plugin on the voice agent. For every live event it writes one JSON line
to stdout, which Cloud Run sends to Cloud Logging as `jsonPayload`:

    speech_start   Gemini Live's voice detection: the caller started speaking
    speech_end     ... and stopped (needs explicit_vad_signal, set in main.py)
    heard          the caller spoke: script (latin, devanagari, bengali) and word count
    audio_start    Buddy started speaking (first audio chunk of a turn)
    interrupted    Gemini Live's voice detection heard the caller over Buddy
    turn_end       Buddy's turn finished or was cut off
    tool           Buddy called a tool

No words are logged, only the script and the number of words. The session
ID and timestamps tie the lines together.

scripts/call_turns.py reads these lines back from Cloud Logging and gives,
per turn, the reply latency and whether the caller barged in and Buddy stopped.
"""

import json
import re

from google.adk.agents.invocation_context import InvocationContext
from google.adk.events import Event
from google.adk.plugins.base_plugin import BasePlugin

def script_of(text: str) -> str:
    """The script a transcript is written in: bengali, devanagari or latin."""
    if re.search(r"[ঀ-৿]", text):
        return "bengali"
    if re.search(r"[ऀ-ॿ]", text):
        return "devanagari"
    return "latin"


class VoiceTracePlugin(BasePlugin):
    """Logs voice turn timing (latency, barge-in); never changes an event."""

    def __init__(self, emit=print) -> None:
        """emit: where each JSON line goes (print, so Cloud Run logs it)."""
        super().__init__(name="voice_trace")
        self._emit = emit
        self._heard: dict[str, str] = {}  # session -> caller's words so far (this utterance)
        self._said: dict[str, str] = {}  # session -> Buddy's words so far (this turn)
        self._speaking: dict[str, bool] = {}  # session -> audio already started this turn

    def _log(self, session: str, kind: str, t: float, **fields) -> None:
        line = {"voice_trace": kind, "session": session, "t": round(t, 3)} | fields
        self._emit(json.dumps(line, ensure_ascii=False), flush=True)

    async def on_event_callback(self, *, invocation_context: InvocationContext, event: Event) -> Event | None:
        """Called by ADK for every event of a call; tracing errors are swallowed."""
        try:
            self._trace(invocation_context.session.id, event)
        except Exception:  # tracing must never break a call
            pass
        return None

    def _trace(self, session: str, event: Event) -> None:
        """Turns one event into trace lines: speech start/end, the caller's and Buddy's words, audio, tools."""
        t = event.timestamp
        if event.voice_activity and event.voice_activity.voice_activity_type:
            kind = event.voice_activity.voice_activity_type.value  # ACTIVITY_START / ACTIVITY_END
            if kind in ("ACTIVITY_START", "ACTIVITY_END"):
                self._log(session, "speech_start" if kind == "ACTIVITY_START" else "speech_end", t,
                          audio_offset=event.voice_activity.audio_offset)
        if event.input_transcription and event.input_transcription.text:
            heard = self._heard.get(session, "") + event.input_transcription.text
            finished = bool(event.input_transcription.finished)
            self._log(session, "heard", t, finished=finished, script=script_of(heard),
                      words=len(heard.split()))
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
                          words=len(said.split()))
            self._speaking[session] = False
