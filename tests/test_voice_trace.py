"""Checks the voice trace plugin and call_turns.py. No audio, no model calls.

Run:
    pytest tests/test_voice_trace.py -v
"""

import asyncio
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

from google.adk.events import Event
from google.genai import types

from bima_buddy.agent import app
from bima_buddy.voice_trace import VoiceTracePlugin, script_of

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("call_turns", ROOT / "scripts" / "call_turns.py")
call_turns = importlib.util.module_from_spec(spec)
spec.loader.exec_module(call_turns)


def test_script_of_each_language():
    assert script_of("मुझे कैशलेस क्लेम चाहिए") == "devanagari"
    assert script_of("আমার একটা হেলথ ইনস্যুরেন্স") == "bengali"
    assert script_of("Mujhe cashless claim chahiye") == "latin"


def test_voice_agent_is_served_with_the_plugin():
    assert app.name == "bima_buddy"
    assert [p.name for p in app.plugins][0] == "voice_trace"  # then Model Armor (test_guardrails.py)


def test_plugin_logs_timing_and_script_but_no_words():
    lines = []
    plugin = VoiceTracePlugin(emit=lambda text, **_: lines.append(json.loads(text)))
    ctx = SimpleNamespace(session=SimpleNamespace(id="s1"))
    audio = types.Content(role="model", parts=[types.Part(inline_data=types.Blob(mime_type="audio/pcm", data=b"x"))])
    events = [
        Event(author="user", timestamp=0.5, voice_activity=types.VoiceActivity(
            voice_activity_type=types.VoiceActivityType.ACTIVITY_START, audio_offset="0.360s")),
        Event(author="user", timestamp=1.0,
              input_transcription=types.Transcription(text="रुकिए! प्राइवेट रूम", finished=True)),
        Event(author="bima_buddy", timestamp=2.0, content=audio),
        Event(author="bima_buddy", timestamp=2.1, content=audio),  # same turn: no second audio_start
        Event(author="bima_buddy", timestamp=2.5,
              output_transcription=types.Transcription(text="कमरे का किराया 5,000 तक")),
        Event(author="bima_buddy", timestamp=3.0, interrupted=True),
    ]
    for event in events:
        assert asyncio.run(plugin.on_event_callback(invocation_context=ctx, event=event)) is None

    kinds = [line["voice_trace"] for line in lines]
    assert kinds == ["speech_start", "heard", "audio_start", "interrupted", "turn_end"]
    assert lines[0]["audio_offset"] == "0.360s"
    assert lines[1]["script"] == "devanagari" and lines[1]["words"] == 3
    assert lines[4]["interrupted"] is True and lines[4]["words"] == 5
    assert "रूम" not in json.dumps(lines, ensure_ascii=False)  # no words in the log


def _line(kind, t, **fields):
    return {"voice_trace": kind, "session": fields.pop("session", "aaaa1111"), "t": t} | fields


def test_call_turns_splits_calls_and_finds_natural_barge_ins():
    # Shaped like session 02c048f2 (6 Dec 2026): two calls in one session.
    lines = [
        _line("speech_start", 0.0, audio_offset="0.6s"), _line("heard", 3.0, script="bengali", words=9),
        _line("speech_end", 3.0, audio_offset="3.6s"), _line("audio_start", 3.3),
        _line("turn_end", 10.0, interrupted=False),
        # the caller talks over Buddy; Gemini Live stops it at once
        _line("speech_start", 12.0, audio_offset="12.6s"), _line("heard", 13.0, script="bengali", words=6),
        _line("speech_end", 13.0, audio_offset="13.6s"), _line("tool", 13.1, name="read_ecard"),
        _line("audio_start", 18.0), _line("speech_start", 20.0, audio_offset="20.6s"),
        _line("turn_end", 20.0, interrupted=True), _line("interrupted", 20.0),
        _line("heard", 22.0, script="bengali", words=5), _line("speech_end", 22.0, audio_offset="22.6s"),
        _line("audio_start", 22.8), _line("turn_end", 30.0, interrupted=False),
        # second call: the audio clock starts again
        _line("speech_start", 60.0, audio_offset="0.8s"), _line("heard", 62.0, script="devanagari", words=7),
        _line("speech_end", 62.0, audio_offset="2.8s"), _line("audio_start", 62.4),
    ]
    rows = call_turns.to_rows(lines)
    assert [(r["call"], r["turn"]) for r in rows] == [(1, 1), (1, 2), (1, 3), (2, 1)]
    first, tool_turn, barge, hindi = rows
    assert first["barge_in"] == "no" and first["reply_s"] == "0.30"
    assert tool_turn["tools"] == "read_ecard" and tool_turn["answer_s"] == "5.00"
    assert (barge["barge_in"], barge["buddy_stopped"], barge["stop_s"], barge["reply_s"]) == ("yes", "yes", "0.00", "0.80")
    assert hindi["language"] == "Hindi" and hindi["barge_in"] == "no"
