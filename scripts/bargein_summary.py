"""Summarises the manual barge-in trials (tests/manual/bargein_log.csv).

Each row is one trial on the live voice agent: Buddy is mid-answer, then
either the caller interrupts (conditions "quiet" and "ward_noise") or only a
burst of ward noise plays and nobody speaks ("noise_only").
scripts/bargein_from_logs.py fills these columns from the voice trace:
    buddy_stopped     yes / no: Buddy stopped talking
    stop_time_s       seconds from the start of the interruption to silence
    understood        yes / no: Buddy then answered the new question
    reply_latency_s   seconds from the end of the interruption to Buddy's reply
Rows with buddy_stopped left empty are not counted yet.

For "noise_only", buddy_stopped = yes is a FALSE barge-in (Buddy stopped
for noise), so lower is better there.

Run from the project root:
    python scripts/bargein_summary.py            the table, as Markdown for the README
"""

import csv
import statistics
import sys
from pathlib import Path

LOG = Path(__file__).resolve().parent.parent / "tests" / "manual" / "bargein_log.csv"
CONDITIONS = ("quiet", "ward_noise", "noise_only")


def _yes(value: str) -> bool:
    return value.strip().lower() in {"yes", "y", "1", "true"}


def _median(values: list[str]) -> str:
    numbers = [float(v) for v in values if v.strip()]
    return f"{statistics.median(numbers):.1f} s" if numbers else "-"


def _share(hits: int, total: int) -> str:
    return f"{hits}/{total} ({100 * hits / total:.0f}%)" if total else "-"


def summarise(rows: list[dict]) -> list[dict]:
    """One result per language and condition, for the trials filled in so far."""
    results = []
    languages = sorted({r["language"] for r in rows}, key=lambda x: (x != "Hindi", x))
    for language in languages:
        for condition in CONDITIONS:
            done = [r for r in rows if r["language"] == language and r["condition"] == condition
                    and r["buddy_stopped"].strip()]
            stopped = sum(_yes(r["buddy_stopped"]) for r in done)
            result = {"language": language, "condition": condition, "trials": len(done)}
            if condition == "noise_only":
                result |= {"stopped": "-", "false_barge_in": _share(stopped, len(done)),
                           "understood": "-", "stop_time": "-", "reply_latency": "-"}
            else:
                result |= {
                    "stopped": _share(stopped, len(done)),
                    "false_barge_in": "-",
                    "understood": _share(sum(_yes(r["understood"]) for r in done),
                                         sum(r["understood"].strip().lower() in {"yes", "no"} for r in done)),
                    "stop_time": _median([r["stop_time_s"] for r in done]),
                    "reply_latency": _median([r["reply_latency_s"] for r in done]),
                }
            results.append(result)
    return results


def to_markdown(results: list[dict]) -> str:
    lines = [
        "| Language | Condition | Trials | Buddy stopped (barge-in) | False barge-in (noise only) "
        "| Understood the interruption | Median stop time | Median reply latency |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in results:
        lines.append(f"| {r['language']} | {r['condition']} | {r['trials']} | {r['stopped']} | "
                     f"{r['false_barge_in']} | {r['understood']} | {r['stop_time']} | {r['reply_latency']} |")
    return "\n".join(lines)


def main() -> None:
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else LOG
    with open(path, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    print(to_markdown(summarise(rows)))


if __name__ == "__main__":
    main()
