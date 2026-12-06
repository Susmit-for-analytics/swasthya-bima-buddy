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


def test_labels_the_test_phrases_in_every_script():
    assert label_heard("Mujhe cashless aur reimbursement claim ka process samjhaiye") == "question"
    assert label_heard("मुझे कैशलेस और रीइंबर्समेंट क्लेम का पूरा प्रोसेस समझाइए") == "question"
    assert label_heard("ক্যাশলেস আর রিইমবার্সমেন্ট ক্লেমের পুরো প্রসেস") == "question"
    assert label_heard("रुकिए! प्राइवेट रूम छह हज़ार का है") == "interruption"
    assert label_heard("একটু থামুন! প্রাইভেট রুম ছয় হাজার টাকা") == "interruption"
    assert label_heard("haan ji") == "other"
    assert mentions_room("आप कितने दिन रुकेंगे? कमरे का किराया...") is True
    assert mentions_room("Cashless mein hospital TPA ko form bhejta hai") is False


def test_voice_agent_is_served_with_the_plugin():
    assert app.name == "bima_buddy"
    assert [p.name for p in app.plugins] == ["voice_trace"]


def test_plugin_logs_labels_and_timing_but_no_words():
    lines = []
    plugin = VoiceTracePlugin(emit=lambda text, **_: lines.append(json.loads(text)))
    ctx = SimpleNamespace(session=SimpleNamespace(id="s1"))
    audio = types.Content(role="model", parts=[types.Part(inline_data=types.Blob(mime_type="audio/pcm", data=b"x"))])
    events = [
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
    assert kinds == ["heard", "audio_start", "interrupted", "turn_end"]
    assert lines[0]["label"] == "interruption" and lines[0]["script"] == "devanagari"
    assert lines[3]["mentions_room"] is True and lines[3]["interrupted"] is True
    assert "रूम" not in json.dumps(lines, ensure_ascii=False)  # no words in the log


def _line(kind, t, **fields):
    return {"voice_trace": kind, "session": fields.pop("session", "aaaa1111"), "t": t} | fields


def test_builds_trials_from_a_trace():
    speech_call = [
        # trial 1: interrupted, reply about the room 0.9 s after the last word
        _line("heard", 10.0, label="question", finished=False),
        _line("heard", 12.0, label="question", finished=True),
        _line("audio_start", 13.0),
        _line("heard", 16.0, label="interruption", finished=False),
        _line("interrupted", 16.4),
        _line("turn_end", 16.4, interrupted=True, mentions_room=False),
        _line("heard", 18.0, label="interruption", finished=True),
        _line("audio_start", 18.9),
        _line("turn_end", 25.0, interrupted=False, mentions_room=True),
        # trial 2: Buddy talked over the caller, reply not about the room
        _line("heard", 40.0, label="question", finished=True),
        _line("audio_start", 41.0),
        _line("heard", 44.0, label="interruption", finished=True),
        _line("turn_end", 50.0, interrupted=False, mentions_room=False),
        _line("audio_start", 51.0),
        _line("turn_end", 55.0, interrupted=False, mentions_room=False),
    ]
    noise_call = [
        _line("heard", 100.0, label="question", finished=True, session="bbbb2222"),
        _line("audio_start", 101.0, session="bbbb2222"),
        _line("heard", 103.0, label="other", finished=True, session="bbbb2222"),
        _line("interrupted", 103.2, session="bbbb2222"),
    ]
    calls = from_logs.sessions_in_order(noise_call + speech_call)
    rows = from_logs.to_rows(calls, [("Hindi", "quiet"), ("Hindi", "noise_only")])

    first, second, noise = rows
    assert (first["buddy_stopped"], first["understood"], first["reply_latency_s"]) == ("yes", "yes", "0.90")
    assert "interrupted 3.4 s into the answer" in first["notes"]
    assert (second["buddy_stopped"], second["understood"]) == ("no", "no")
    assert noise["condition"] == "noise_only" and noise["buddy_stopped"] == "yes"  # a false barge-in
    assert "noise transcribed as speech 1x" in noise["notes"]
    assert [r["trial_id"] for r in rows] == ["T01", "T02", "T03"]
