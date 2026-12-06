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

Per trial it reads:
    buddy_stopped     Gemini Live sent `interrupted` during the answer
                      (noise_only: a false barge-in)
    understood        after the interruption, Buddy's reply talked about the
                      room, rent or days, or it called the estimator
    reply_latency_s   from the caller's last word of the interruption to
                      Buddy's first audio of the reply (server side)
stop_time_s stays empty: when the caller started speaking is only in the
audio, not in the trace.

Run from the project root:
    python scripts/bargein_from_logs.py                 last 3 hours, print the rows
    python scripts/bargein_from_logs.py --write         ... and write the CSV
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
    """Groups the caller's "heard" lines into utterances (one ends at finished=True)."""
    result, current = [], None
    for line in call:
        if line["voice_trace"] != "heard":
            continue
        if current is None:
            current = {"voice_trace": "utterance", "t": line["t"], "last_t": line["t"], "label": "other"}
            result.append(current)
        current["last_t"] = line["t"]
        current["label"] = line.get("label", "other")
        if line.get("finished"):
            current = None
    return result


def trials_in_call(call: list[dict]) -> list[dict]:
    """Splits one call into trials: each long question starts a new one."""
    timeline = sorted([x for x in call if x["voice_trace"] != "heard"] + utterances(call), key=lambda x: x["t"])
    trials: list[dict] = []
    current = None
    for item in timeline:
        kind = item["voice_trace"]
        if kind == "utterance" and item["label"] == "question":
            if current is None or current["answer_start"] is not None:
                current = {"start": item["t"], "answer_start": None, "interrupted_at": None,
                           "interruption_at": None, "interruption_last_word": None,
                           "reply_start": None, "understood": False, "heard_other": 0}
                trials.append(current)
            continue
        if current is None:
            continue
        if kind == "utterance" and item["label"] == "interruption" and current["interruption_at"] is None:
            current["interruption_at"] = item["t"]
            current["interruption_last_word"] = item["last_t"]
        elif kind == "utterance":
            current["heard_other"] += 1
        elif kind == "audio_start":
            if current["answer_start"] is None:
                current["answer_start"] = item["t"]
            elif current["interruption_at"] is not None and current["reply_start"] is None:
                current["reply_start"] = item["t"]  # Buddy's first audio after the interruption began
        elif kind == "interrupted" and current["answer_start"] is not None and current["interrupted_at"] is None:
            current["interrupted_at"] = item["t"]
        elif (kind == "turn_end" and current["interruption_at"] is not None
              and not item.get("interrupted") and item.get("mentions_room")):
            current["understood"] = True
        elif kind == "tool" and item.get("name") == "estimate_out_of_pocket" and current["interruption_at"] is not None:
            current["understood"] = True
    for trial in trials:
        trial["interruption_heard"] = trial["interruption_at"] is not None
    return trials


def to_rows(calls: list[list[dict]], plan: list[tuple[str, str]]) -> list[dict]:
    rows = []
    for (language, condition), call in zip(plan, calls):
        for n, trial in enumerate(trials_in_call(call), start=1):
            stopped = trial["interrupted_at"] is not None
            latency = ""
            if trial["reply_start"] is not None and trial["interruption_last_word"] is not None:
                gap = trial["reply_start"] - trial["interruption_last_word"]
                latency = f"{gap:.2f}" if gap >= 0 else ""
            notes = [f"session {call[0]['session'][:8]}"]
            if stopped and trial["answer_start"] is not None:
                notes.append(f"interrupted {trial['interrupted_at'] - trial['answer_start']:.1f} s into the answer")
            if condition == "noise_only" and trial["heard_other"]:
                notes.append(f"noise transcribed as speech {trial['heard_other']}x")
            if condition != "noise_only" and not trial["interruption_heard"]:
                notes.append("interruption not heard")
            rows.append({
                "date": dt.datetime.fromtimestamp(trial["start"], IST).strftime("%Y-%m-%d %H:%M"),
                "language": language, "condition": condition, "trial": n,
                "interruption": "(nobody speaks: noise burst only)" if condition == "noise_only" else PHRASES[language],
                "buddy_stopped": "yes" if stopped else "no",
                "stop_time_s": "",
                "understood": "" if condition == "noise_only" else ("yes" if trial["understood"] else "no"),
                "reply_latency_s": "" if condition == "noise_only" else latency,
                "notes": "; ".join(notes),
            })
    for i, row in enumerate(rows, start=1):
        row["trial_id"] = f"T{i:02d}"
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--since", default="3h", help="how far back to read Cloud Logging (default 3h)")
    parser.add_argument("--file", type=Path, help="read trace lines from a local file instead")
    parser.add_argument("--plan", default=DEFAULT_PLAN, help="language:condition per call, oldest call first")
    parser.add_argument("--write", action="store_true", help=f"write {LOG.relative_to(ROOT)}")
    args = parser.parse_args()

    lines = read_file(args.file) if args.file else read_cloud_logging(args.since)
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
