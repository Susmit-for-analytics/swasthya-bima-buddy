"""Checks the voice trace plugin and the barge-in log builder. No audio, no model calls.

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
from bima_buddy.voice_trace import VoiceTracePlugin, label_heard, mentions_room

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("bargein_from_logs", ROOT / "scripts" / "bargein_from_logs.py")
from_logs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(from_logs)
spec = importlib.util.spec_from_file_location("call_turns", ROOT / "scripts" / "call_turns.py")
call_turns = importlib.util.module_from_spec(spec)
spec.loader.exec_module(call_turns)


def test_labels_the_test_phrases_in_every_script():
    assert label_heard("Mujhe cashless aur reimbursement claim ka process samjhaiye") == "question"
    assert label_heard("मुझे कैशलेस और रीइंबर्समेंट क्लेम का पूरा प्रोसेस समझाइए") == "question"
    assert label_heard("ক্যাশলেস আর রিইমবার্সমেন্ট ক্লেমের পুরো প্রসেস") == "question"
    assert label_heard("मुझे पॉलिसी क्लेम रीइम्बर्समेंट में कुछ डिटेल्स चाहिए।") == "question"  # seen on Cloud Run
    assert label_heard("रुकिए! प्राइवेट रूम छह हज़ार का है") == "interruption"
    assert label_heard("একটু থামুন! প্রাইভেট রুম ছয় হাজার টাকা") == "interruption"
    assert label_heard("haan ji") == "other"
    assert mentions_room("आप कितने दिन रुकेंगे? कमरे का किराया...") is True
    assert mentions_room("Cashless mein hospital TPA ko form bhejta hai") is False


def test_voice_agent_is_served_with_the_plugin():
    assert app.name == "bima_buddy"
    assert [p.name for p in app.plugins][0] == "voice_trace"  # then Model Armor (test_guardrails.py)


def test_plugin_logs_labels_and_timing_but_no_words():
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
    assert lines[1]["label"] == "interruption" and lines[1]["script"] == "devanagari"
    assert lines[4]["mentions_room"] is True and lines[4]["interrupted"] is True
    assert "रूम" not in json.dumps(lines, ensure_ascii=False)  # no words in the log


def _line(kind, t, **fields):
    return {"voice_trace": kind, "session": fields.pop("session", "aaaa1111"), "t": t} | fields


def test_builds_trials_from_speech_signals():
    # Shaped like a real trace (synthetic speech through Runner.run_live, 6 Dec 2026):
    # the transcript arrives together with speech_end.
    speech_call = [
        # trial 1: interrupted at once, reply about the room 0.68 s after the caller stopped
        _line("speech_start", 10.0), _line("heard", 12.0, label="question", finished=True),
        _line("speech_end", 12.0), _line("audio_start", 12.5),
        _line("speech_start", 15.3), _line("interrupted", 15.3),
        _line("turn_end", 15.3, interrupted=True, mentions_room=False),
        _line("heard", 18.0, label="interruption", finished=True), _line("speech_end", 18.0),
        _line("audio_start", 18.68), _line("turn_end", 25.0, interrupted=False, mentions_room=True),
        # trial 2: Buddy talked over the caller; reply not about the room
        _line("speech_start", 40.0), _line("heard", 41.0, label="question", finished=True),
        _line("speech_end", 41.0), _line("audio_start", 41.5),
        _line("speech_start", 44.0), _line("heard", 46.0, label="other", finished=True), _line("speech_end", 46.0),
        _line("turn_end", 50.0, interrupted=False, mentions_room=False),
        _line("audio_start", 50.4), _line("turn_end", 55.0, interrupted=False, mentions_room=False),
    ]
    noise_call = [
        _line("speech_start", 100.0, session="bbbb2222"),
        _line("heard", 101.0, label="question", finished=True, session="bbbb2222"),
        _line("speech_end", 101.0, session="bbbb2222"), _line("audio_start", 101.5, session="bbbb2222"),
        _line("speech_start", 104.0, session="bbbb2222"), _line("interrupted", 104.1, session="bbbb2222"),
        _line("speech_end", 105.0, session="bbbb2222"),
    ]
    calls = from_logs.sessions_in_order(noise_call + speech_call)
    rows = from_logs.to_rows(calls, [("Hindi", "quiet"), ("Hindi", "noise_only")])

    first, second, noise = rows
    assert (first["buddy_stopped"], first["stop_time_s"], first["understood"], first["reply_latency_s"]) == (
        "yes", "0.00", "yes", "0.68")
    assert "speech 2.8 s into the answer, heard as interruption" in first["notes"]
    assert (second["buddy_stopped"], second["understood"], second["reply_latency_s"]) == ("no", "check", "4.40")
    assert noise["condition"] == "noise_only" and noise["buddy_stopped"] == "yes"  # a false barge-in
    assert noise["stop_time_s"] == "" and noise["understood"] == ""
    assert [r["trial_id"] for r in rows] == ["T01", "T02", "T03"]


def test_old_traces_without_speech_signals_still_split():
    call = [_line("heard", 1.0, label="question", finished=True), _line("audio_start", 1.0),
            _line("interrupted", 2.8), _line("heard", 6.0, label="interruption", finished=True),
            _line("audio_start", 6.0)]
    (row,) = from_logs.to_rows(from_logs.sessions_in_order(call), [("Hindi", "quiet")])
    assert row["buddy_stopped"] == "no"  # without speech_start the trace cannot tie the stop to the caller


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
