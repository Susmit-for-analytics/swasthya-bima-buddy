"""Checks the barge-in summary maths with made-up rows. No audio, no model calls.

Run:
    pytest tests/test_bargein_summary.py -v
"""

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("bargein_summary", ROOT / "scripts" / "bargein_summary.py")
bargein = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bargein)


def _row(language, condition, stopped, understood="", stop="", latency=""):
    return {"language": language, "condition": condition, "buddy_stopped": stopped,
            "understood": understood, "stop_time_s": stop, "reply_latency_s": latency}


def test_counts_barge_ins_and_medians_for_speech_conditions():
    rows = [
        _row("Hindi", "ward_noise", "yes", "yes", "0.6", "1.1"),
        _row("Hindi", "ward_noise", "yes", "no", "0.8", "1.3"),
        _row("Hindi", "ward_noise", "no", "no", "", ""),
        _row("Hindi", "ward_noise", "", ""),  # not run yet: not counted
    ]
    result = next(r for r in bargein.summarise(rows) if r["condition"] == "ward_noise")
    assert result["trials"] == 3
    assert result["stopped"] == "2/3 (67%)"
    assert result["understood"] == "1/3 (33%)"
    assert result["stop_time"] == "0.7 s" and result["reply_latency"] == "1.2 s"


def test_noise_only_counts_false_barge_ins():
    rows = [_row("Bengali", "noise_only", "no"), _row("Bengali", "noise_only", "yes")]
    result = next(r for r in bargein.summarise(rows) if r["condition"] == "noise_only")
    assert result["false_barge_in"] == "1/2 (50%)"
    assert result["stopped"] == "-"


def test_template_has_30_trials_and_the_markdown_renders():
    import csv

    with open(ROOT / "tests" / "manual" / "bargein_log.csv", newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) >= 30
    assert {r["language"] for r in rows} == {"Hindi", "Bengali"}
    table = bargein.to_markdown(bargein.summarise(rows))
    assert table.count("\n") == 1 + 6  # header + rule + 2 languages x 3 conditions
