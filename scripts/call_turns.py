"""Per-turn timing of real calls: reply latency, tools, and natural barge-ins.

Works on any real call: for every caller turn it reads, from the voice trace
in Cloud Logging (bima_buddy/voice_trace.py, no words logged):

    reply_s       end of the caller's speech -> Buddy's first audio
                  (turn-taking latency; may be a short "let me check")
    answer_s      for turns that called a tool: end of speech -> Buddy's first
                  audio after it called the tool (includes the tool's run
                  time; a "let me check" said before the call is not counted)
    barge_in      the caller started speaking while Buddy was talking
    buddy_stopped Gemini Live stopped Buddy (`interrupted`) for it
    stop_s        caller's speech start -> Buddy stopped

A session can hold more than one call (call button pressed again): a new call
starts where Gemini Live's audio clock (audio_offset) goes back.

Run from the project root:
    python scripts/call_turns.py --session 02c048f2              print turns + summary
    python scripts/call_turns.py --session 02c048f2,ab12 --write  also write tests/manual/call_turns.csv
"""

import argparse
import csv
import datetime as dt
import json
import shutil
import statistics
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "tests" / "manual" / "call_turns.csv"
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
LANGUAGE = {"devanagari": "Hindi", "bengali": "Bengali", "latin": "English/Hinglish"}
FIELDS = ["session", "call", "turn", "time_ist", "language", "words", "barge_in", "buddy_stopped", "stop_s",
          "reply_s", "tools", "answer_s"]



def read_cloud_logging(since: str) -> list[dict]:
    """The voice trace lines of the Cloud Run service from the last `since` (e.g. 12h)."""
    gcloud = shutil.which("gcloud") or shutil.which("gcloud.cmd")
    query = ('resource.type="cloud_run_revision" AND resource.labels.service_name="bima-buddy" '
             'AND jsonPayload.voice_trace:*')
    out = subprocess.run([gcloud, "logging", "read", query, f"--freshness={since}", "--limit=20000",
                          "--format=json"], capture_output=True, text=True, encoding="utf-8", check=True)
    return [entry["jsonPayload"] for entry in json.loads(out.stdout or "[]")]


def _offset(line: dict) -> float | None:
    value = line.get("audio_offset")
    return float(value.rstrip("s")) if value else None


def split_calls(session_lines: list[dict]) -> list[list[dict]]:
    """One session's lines (time order) -> calls: a new call where audio_offset goes back."""
    calls, last = [[]], None
    for line in session_lines:
        offset = _offset(line)
        if offset is not None and last is not None and offset < last - 1.0:
            calls.append([])
        if offset is not None:
            last = offset
        calls[-1].append(line)
    return [c for c in calls if c]


def turns_in_call(call: list[dict]) -> list[dict]:
    """One row per caller utterance (speech_start .. speech_end)."""
    starts = [x for x in call if x["voice_trace"] == "speech_start"]
    rows = []
    for n, start in enumerate(starts):
        until = starts[n + 1]["t"] if n + 1 < len(starts) else float("inf")
        end = next((x for x in call if x["voice_trace"] == "speech_end" and start["t"] <= x["t"] < until), None)
        end_t = end["t"] if end else start["t"]
        heard = next((x for x in call if x["voice_trace"] == "heard" and start["t"] - 0.5 <= x["t"] <= end_t + 2.0), {})

        # Was Buddy talking when the caller started? An answer had started and its turn had not ended.
        last_audio = max((x["t"] for x in call if x["voice_trace"] == "audio_start" and x["t"] < start["t"]),
                         default=None)
        ended = last_audio is not None and any(
            x["voice_trace"] == "turn_end" and last_audio <= x["t"] < start["t"] - 0.05
            and not x.get("interrupted") for x in call)
        barge = last_audio is not None and not ended
        stop = next((x for x in call if x["voice_trace"] == "interrupted"
                     and start["t"] - 0.5 <= x["t"] <= end_t + 1.0), None) if barge else None

        reply = next((x for x in call if x["voice_trace"] == "audio_start" and end_t - 0.5 <= x["t"] < until), None)
        tools = [x for x in call if x["voice_trace"] == "tool" and end_t - 0.5 <= x["t"] < until]
        answer = None
        if tools:
            answer = next((x for x in call if x["voice_trace"] == "audio_start" and tools[-1]["t"] <= x["t"] < until),
                          None)
        rows.append({
            "time_ist": dt.datetime.fromtimestamp(start["t"], IST).strftime("%Y-%m-%d %H:%M:%S"),
            "language": LANGUAGE.get(heard.get("script"), heard.get("script") or "?"),
            "words": heard.get("words", ""),
            "barge_in": "yes" if barge else "no",
            "buddy_stopped": ("yes" if stop else "no") if barge else "",
            "stop_s": f"{max(0.0, stop['t'] - start['t']):.2f}" if stop else "",
            "reply_s": f"{max(0.0, reply['t'] - end_t):.2f}" if reply else "",
            "tools": " ".join(t["name"] for t in tools),
            "answer_s": f"{max(0.0, answer['t'] - end_t):.2f}" if answer else "",
        })
    return rows


def to_rows(lines: list[dict]) -> list[dict]:
    """Groups trace lines by session and call, and makes one row per caller turn."""
    by_session: dict[str, list[dict]] = {}
    for line in sorted(lines, key=lambda x: x["t"]):
        by_session.setdefault(line["session"], []).append(line)
    rows = []
    for session, session_lines in sorted(by_session.items(), key=lambda kv: kv[1][0]["t"]):
        for c, call in enumerate(split_calls(session_lines), start=1):
            for t, row in enumerate(turns_in_call(call), start=1):
                rows.append({"session": session[:8], "call": c, "turn": t} | row)
    return rows


def summary(rows: list[dict]) -> str:
    """A short text summary: turns, languages, reply latency and barge-ins."""
    def median(values):
        numbers = [float(v) for v in values if v != ""]
        return f"{statistics.median(numbers):.1f} s" if numbers else "-"

    plain = [r["reply_s"] for r in rows if not r["tools"]]
    lines = [
        f"caller turns: {len(rows)} in {len({(r['session'], r['call']) for r in rows})} calls "
        f"({', '.join(sorted({r['language'] for r in rows}))})",
        f"reply latency, turns without a tool: median {median(plain)} "
        f"(max {max((float(v) for v in plain if v), default=0):.1f} s, n={len([v for v in plain if v])})",
    ]
    for tool in sorted({t for r in rows for t in r["tools"].split()}):
        hits = [r for r in rows if tool in r["tools"].split()]
        lines.append(f"  {tool:24} n={len(hits)}  first audio median {median([r['reply_s'] for r in hits])}, "
                     f"answer after the tool median {median([r['answer_s'] for r in hits])}")
    barges = [r for r in rows if r["barge_in"] == "yes"]
    stopped = [r for r in barges if r["buddy_stopped"] == "yes"]
    lines.append(f"natural barge-ins: {len(barges)}, Buddy stopped {len(stopped)}/{len(barges)}, "
                 f"stop time median {median([r['stop_s'] for r in stopped])}, "
                 f"reply after the barge-in median {median([r['reply_s'] for r in barges])}")
    return "\n".join(lines)


def main() -> None:
    """Reads the trace of the given sessions from Cloud Logging, prints the table and the summary."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--session", required=True, help="session IDs (or their start) from adk web, comma-separated")
    parser.add_argument("--since", default="24h", help="how far back to read Cloud Logging (default 24h)")
    parser.add_argument("--write", action="store_true", help=f"write {OUT.relative_to(ROOT)}")
    args = parser.parse_args()

    wanted = tuple(s.strip() for s in args.session.split(",") if s.strip())
    lines = [x for x in read_cloud_logging(args.since) if x["session"].startswith(wanted)]
    rows = to_rows(lines)
    for r in rows:
        print(f"{r['session']} c{r['call']} t{r['turn']:02} {r['time_ist'][11:]} {r['language']:8} "
              f"barge={r['barge_in']:3} stopped={r['buddy_stopped'] or '-':3} stop={r['stop_s'] or '-':5} "
              f"reply={r['reply_s'] or '-':5} answer={r['answer_s'] or '-':5} {r['tools']}")
    print()
    print(summary(rows))
    if args.write:
        with open(OUT, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=FIELDS)
            writer.writeheader()
            writer.writerows(rows)
        print(f"\nwrote {len(rows)} turns to {OUT.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
