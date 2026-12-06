"""Fills the barge-in log from the voice agent's own trace (no stopwatch).

The voice agent logs one JSON line per live event (bima_buddy/voice_trace.py).
This script reads those lines from Cloud Logging, splits each call into
trials and writes tests/manual/bargein_log.csv.

How to run the test (6 calls, in this order, one condition per call):
    1 Hindi quiet   2 Hindi ward_noise   3 Hindi noise_only
    4 Bengali quiet 5 Bengali ward_noise 6 Bengali noise_only
In each call, 5 times: ask the long question, and about 3 seconds into
Buddy's answer interrupt (or, for noise_only, play a noise burst and stay
quiet). Calls without the long question are ignored.

Per trial it reads (all times on the server, from Gemini Live's own
speech_start / speech_end signals):
    buddy_stopped     Gemini Live sent `interrupted` while the caller spoke over
                      Buddy's answer (noise_only: a false barge-in)
    stop_time_s       from speech_start of the interruption to `interrupted`
    understood        Buddy's reply talked about the room, rent or days, or it
                      called the estimator
    reply_latency_s   from speech_end of the interruption to Buddy's first audio

Run from the project root:
    python scripts/bargein_from_logs.py                 last 3 hours, print the rows
    python scripts/bargein_from_logs.py --write         ... and write the CSV
    python scripts/bargein_from_logs.py --from 16:30 --write   only calls started at/after 16:30 IST
    python scripts/bargein_from_logs.py --session 9440d6c0 --plan Hindi:quiet   one call (ID from adk web)
    python scripts/bargein_from_logs.py --session e3e4a2bf,9440d6c0 --plan Hindi:quiet,Hindi:quiet --write
    python scripts/bargein_from_logs.py --since 1h --plan Hindi:quiet,Hindi:ward_noise
    python scripts/bargein_from_logs.py --file trace.jsonl   lines from a local run (adk web > trace.jsonl)
"""

import argparse
import csv
import datetime as dt
import json
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "tests" / "manual" / "bargein_log.csv"
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
DEFAULT_PLAN = ("Hindi:quiet,Hindi:ward_noise,Hindi:noise_only,"
                "Bengali:quiet,Bengali:ward_noise,Bengali:noise_only")
PHRASES = {
    "Hindi": "Rukiye! Private room chhe hazaar ka hai, humein kitna dena padega?",
    "Bengali": "Ektu thamun! Private room chhoy hajar taka, amader koto dite hobe?",
}
FIELDS = ["trial_id", "date", "language", "condition", "trial", "interruption", "buddy_stopped",
          "stop_time_s", "understood", "reply_latency_s", "notes"]


def read_cloud_logging(since: str) -> list[dict]:
    gcloud = shutil.which("gcloud") or shutil.which("gcloud.cmd")
    query = ('resource.type="cloud_run_revision" AND resource.labels.service_name="bima-buddy" '
             'AND jsonPayload.voice_trace:*')
    out = subprocess.run([gcloud, "logging", "read", query, f"--freshness={since}", "--limit=20000",
                          "--format=json"], capture_output=True, text=True, encoding="utf-8", check=True)
    return [entry["jsonPayload"] for entry in json.loads(out.stdout or "[]")]


def read_file(path: Path) -> list[dict]:
    lines = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        raw = raw.strip()
        if raw.startswith("{") and '"voice_trace"' in raw:
            lines.append(json.loads(raw))
    return lines


def sessions_in_order(lines: list[dict]) -> list[list[dict]]:
    """Calls with at least one long question, oldest first; each call's lines in time order."""
    by_session: dict[str, list[dict]] = {}
    for line in lines:
        by_session.setdefault(line["session"], []).append(line)
    calls = [sorted(v, key=lambda x: x["t"]) for v in by_session.values()]
    calls = [c for c in calls if any(_is(x, "heard", "question") for x in c)]
    return sorted(calls, key=lambda c: c[0]["t"])


def _is(line: dict, kind: str, label: str | None = None) -> bool:
    return line["voice_trace"] == kind and (label is None or line.get("label") == label)


def utterances(call: list[dict]) -> list[dict]:
    """The caller's utterances: from Gemini Live's speech_start / speech_end, labelled by the transcript.

    The transcript ("heard") arrives with speech_end, so each utterance takes the
    label of the first "heard" line between its start and 2 s after its end.
    Calls traced before speech signals existed fall back to the "heard" lines alone.
    """
    marks = [x for x in call if x["voice_trace"] in ("speech_start", "speech_end")]
    heard = [x for x in call if x["voice_trace"] == "heard"]
    result = []
    if marks:
        for line in marks:
            if line["voice_trace"] == "speech_start":
                result.append({"start": line["t"], "end": None, "label": "other"})
            elif result and result[-1]["end"] is None:
                result[-1]["end"] = line["t"]
        for u in result:
            u["end"] = u["end"] if u["end"] is not None else u["start"]
            match = next((h for h in heard if u["start"] - 0.5 <= h["t"] <= u["end"] + 2.0), None)
            if match:
                u["label"] = match.get("label", "other")
    else:
        result = [{"start": h["t"], "end": h["t"], "label": h.get("label", "other")} for h in heard]
    return result


def _first(call: list[dict], kind: str, after: float, before: float = float("inf"), **match) -> dict | None:
    return next((x for x in call if x["voice_trace"] == kind and after <= x["t"] < before
                 and all(x.get(k) == v for k, v in match.items())), None)


def trials_in_call(call: list[dict]) -> list[dict]:
    """One trial per long question: Buddy's answer, the next utterance over it, and Buddy's reply."""
    spoken = utterances(call)
    questions = [i for i, u in enumerate(spoken) if u["label"] == "question"]
    trials = []
    for n, qi in enumerate(questions):
        question = spoken[qi]
        until = spoken[questions[n + 1]]["start"] if n + 1 < len(questions) else float("inf")
        answer = _first(call, "audio_start", question["end"] - 0.5, until)
        trial = {"start": question["start"], "answer_start": answer["t"] if answer else None,
                 "interrupted_at": None, "barge_start": None, "barge_end": None, "barge_label": None,
                 "reply_start": None, "understood": False, "noise_utterances": 0}
        trials.append(trial)
        if not answer:
            continue
        # The first utterance after Buddy started answering: the interruption (or the noise).
        barge = next((u for u in spoken[qi + 1:] if u["start"] >= answer["t"] and u["start"] < until), None)
        trial["noise_utterances"] = sum(1 for u in spoken[qi + 1:] if answer["t"] <= u["start"] < until)
        if not barge:
            continue
        trial |= {"barge_start": barge["start"], "barge_end": barge["end"], "barge_label": barge["label"]}
        stop = _first(call, "interrupted", answer["t"], barge["end"] + 1.0)
        if stop and stop["t"] >= barge["start"] - 0.5:
            trial["interrupted_at"] = stop["t"]
        reply = _first(call, "audio_start", barge["end"] - 0.5, until)
        if reply:
            trial["reply_start"] = reply["t"]
            room = _first(call, "turn_end", reply["t"], until, interrupted=False, mentions_room=True)
            tool = _first(call, "tool", barge["end"] - 0.5, until, name="estimate_out_of_pocket")
            trial["understood"] = bool(room or tool)
    return trials


def _understood(trial: dict) -> str:
    """yes / no for the test phrase; "check" when the caller said something else."""
    if trial["barge_start"] is None:
        return "no"
    if trial["barge_label"] != "interruption":
        return "check"  # not the room question: the room-words test does not apply
    return "yes" if trial["understood"] else "no"


def to_rows(calls: list[list[dict]], plan: list[tuple[str, str]]) -> list[dict]:
    rows = []
    for (language, condition), call in zip(plan, calls):
        for n, trial in enumerate(trials_in_call(call), start=1):
            stopped = trial["interrupted_at"] is not None
            stop_time = latency = ""
            if stopped and trial["barge_start"] is not None:
                stop_time = f"{max(0.0, trial['interrupted_at'] - trial['barge_start']):.2f}"
            if trial["reply_start"] is not None and trial["barge_end"] is not None:
                latency = f"{max(0.0, trial['reply_start'] - trial['barge_end']):.2f}"
            notes = [f"session {call[0]['session'][:8]}"]
            if trial["answer_start"] is None:
                notes.append("Buddy did not start answering")
            elif trial["barge_start"] is None:
                notes.append("no speech detected over the answer")
            else:
                notes.append(f"speech {trial['barge_start'] - trial['answer_start']:.1f} s into the answer, "
                             f"heard as {trial['barge_label']}")
                if trial["barge_label"] != "interruption" and condition != "noise_only":
                    notes.append("not the test phrase: check the reply by hand")
            if trial["noise_utterances"] > 1:
                notes.append(f"{trial['noise_utterances']} utterances over the answer")
            speech = condition != "noise_only"
            rows.append({
                "date": dt.datetime.fromtimestamp(trial["start"], IST).strftime("%Y-%m-%d %H:%M"),
                "language": language, "condition": condition, "trial": n,
                "interruption": PHRASES.get(language, "") if speech else "(nobody speaks: noise burst only)",
                "buddy_stopped": "yes" if stopped else "no",
                "stop_time_s": stop_time if speech else "",
                "understood": _understood(trial) if speech else "",
                "reply_latency_s": latency if speech else "",
                "notes": "; ".join(notes),
            })
    for i, row in enumerate(rows, start=1):
        row["trial_id"] = f"T{i:02d}"
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--since", default="3h", help="how far back to read Cloud Logging (default 3h)")
    parser.add_argument("--file", type=Path, help="read trace lines from a local file instead")
    parser.add_argument("--from", dest="start", help="only calls that started at or after HH:MM, India time, today")
    parser.add_argument("--session", help="only these calls: session IDs (or their start) from adk web, comma-separated")
    parser.add_argument("--plan", default=DEFAULT_PLAN, help="language:condition per call, oldest call first")
    parser.add_argument("--write", action="store_true", help=f"write {LOG.relative_to(ROOT)}")
    args = parser.parse_args()

    lines = read_file(args.file) if args.file else read_cloud_logging(args.since)
    if args.start:
        hour, minute = (int(x) for x in args.start.split(":"))
        start = dt.datetime.now(IST).replace(hour=hour, minute=minute, second=0, microsecond=0).timestamp()
        first_seen: dict[str, float] = {}
        for line in lines:
            first_seen[line["session"]] = min(first_seen.get(line["session"], line["t"]), line["t"])
        lines = [x for x in lines if first_seen[x["session"]] >= start]
    if args.session:
        wanted = tuple(s.strip() for s in args.session.split(",") if s.strip())
        lines = [x for x in lines if x["session"].startswith(wanted)]
    calls = sessions_in_order(lines)
    plan = [tuple(item.split(":")) for item in args.plan.split(",")]
    print(f"{len(lines)} trace lines, {len(calls)} calls with the long question; plan has {len(plan)} calls")
    if len(calls) > len(plan):
        print(f"using the LAST {len(plan)} calls")
        calls = calls[-len(plan):]

    rows = to_rows(calls, plan)
    for row in rows:
        print(f"{row['trial_id']} {row['language']:8} {row['condition']:11} stopped={row['buddy_stopped']:3} "
              f"understood={row['understood'] or '-':3} latency={row['reply_latency_s'] or '-':5}  {row['notes']}")
    if args.write:
        with open(LOG, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=FIELDS)
            writer.writeheader()
            writer.writerows(rows)
        print(f"wrote {len(rows)} trials to {LOG.relative_to(ROOT)}; now run: python scripts/bargein_summary.py")


if __name__ == "__main__":
    main()
