"""Measures how accurate the e-card reader is on every sample photo.

Runs the same pipeline the app uses (read_photo: blur check, Gemini 3.8
Flash, format checks) on all photos in samples/ecards/ and compares every
field with the answer key, samples/ecards/truth.json. Each field ends up in
one of four buckets:

    correct           read right, nothing to ask
    confirm (needed)  read wrong, but in please_confirm: the caller is asked
                      and corrects it, so the mistake is caught
    confirm (extra)   read right, but in please_confirm anyway: one extra
                      "sahi hai?" for the caller, harmless
    silent error      read wrong and NOT in please_confirm: the dangerous
                      case, because nobody would check it. Target: 0.

A refused photo (too blurry) counts as refused: no fields are read, and the
caller is asked for a retake.

Values are compared by meaning, not by spelling: case and spaces are
ignored, sum insured is compared as rupees ("5,00,000" = "5 Lakh"), dates as
dates, policy and member numbers with spaces removed.

Run from the project root (makes the photos first if they are missing):
    python scripts/make_sample_ecards.py
    python scripts/ecard_accuracy.py
Prints the tables for the README and writes every reading to
samples/ecards/accuracy.json.
"""

import asyncio
import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))  # so "bima_buddy" imports when run as a script

from bima_buddy.tools.ecard import (  # noqa: E402
    BLUR_THRESHOLD,
    CONFIDENCE_THRESHOLD,
    blur_score,
    parse_date,
    parse_rupees,
    read_photo,
)

SAMPLES = ROOT / "samples" / "ecards"
CONDITIONS = ("sharp", "blur", "tilt", "dark", "glare", "shake", "small", "heavy_blur")
PARALLEL = 4  # Gemini calls at once


def same(field: str, read: str | None, true: str) -> bool:
    """True if the value read means the same as the printed value."""
    if not read:
        return False
    if field == "sum_insured":
        return parse_rupees(read) == parse_rupees(true)
    if field in ("valid_from", "valid_to"):
        return parse_date(read) == parse_date(true)
    norm = lambda s: " ".join(s.split()).casefold()  # noqa: E731
    if field in ("policy_number", "member_id", "tpa_helpline"):
        norm = lambda s: "".join(s.split()).casefold()  # noqa: E731
    return norm(read) == norm(true)


async def read_one(path: Path, truth: dict, gate: asyncio.Semaphore) -> dict:
    """Reads one sample photo and compares every field with the answer key."""
    # Longest name first, so "x_heavy_blur" is not taken for condition "blur".
    card_name, condition = next(
        (path.stem[: -len(c) - 1], c)
        for c in sorted(CONDITIONS, key=len, reverse=True)
        if path.stem.endswith("_" + c)
    )
    data = path.read_bytes()
    async with gate:
        result = await read_photo(data, "image/png")
    row = {
        "photo": path.name,
        "card": card_name,
        "condition": condition,
        "blur_score": round(blur_score(data)),
        "refused": result["status"] != "success",
        "fields": {},
    }
    if row["refused"]:
        row["reason"] = result["error_message"]
        return row
    for field, true_value in truth[card_name].items():
        read_value = result["card"].get(field)
        ok = same(field, read_value, true_value)
        asked = field in result["please_confirm"]
        bucket = (
            "correct" if ok and not asked
            else "confirm_extra" if ok
            else "confirm_needed" if asked
            else "silent_error"
        )
        row["fields"][field] = {"true": true_value, "read": read_value, "bucket": bucket}
    return row


def tables(rows: list[dict]) -> str:
    """The accuracy table per photo condition, as Markdown."""
    by_condition = defaultdict(list)
    for row in rows:
        by_condition[row["condition"]].append(row)

    out = [
        "| Photo condition | Photos | Refused (retake) | Blur score | Fields correct | "
        "Wrong, caught by read-back | Read right, asked anyway | Silent errors |",
        "|---|---|---|---|---|---|---|---|",
    ]
    total = defaultdict(int)
    for condition in CONDITIONS:
        group = by_condition.get(condition, [])
        if not group:
            continue
        counts = defaultdict(int)
        for row in group:
            for f in row["fields"].values():
                counts[f["bucket"]] += 1
        n_fields = sum(counts.values())
        refused = sum(r["refused"] for r in group)
        scores = [r["blur_score"] for r in group]
        correct = counts["correct"] + counts["confirm_extra"]
        out.append(
            f"| {condition} | {len(group)} | {refused} | {min(scores)} to {max(scores)} | "
            + (f"{correct} / {n_fields}" if n_fields else "-")
            + f" | {counts['confirm_needed']} | {counts['confirm_extra']} | {counts['silent_error']} |"
        )
        total["photos"] += len(group)
        total["refused"] += refused
        total["fields"] += n_fields
        total["correct"] += correct
        for k in ("confirm_needed", "confirm_extra", "silent_error"):
            total[k] += counts[k]
    out.append(
        f"| **all** | {total['photos']} | {total['refused']} | | "
        f"**{total['correct']} / {total['fields']}** | {total['confirm_needed']} | "
        f"{total['confirm_extra']} | **{total['silent_error']}** |"
    )

    mistakes = [
        f"| {row['photo']} | {field} | {f['true']} | {f['read']} | {f['bucket']} |"
        for row in rows
        for field, f in row["fields"].items()
        if f["bucket"] != "correct"
    ]
    if mistakes:
        out += ["", "| Photo | Field | On the card | Read as | Bucket |", "|---|---|---|---|---|", *mistakes]
    return "\n".join(out)


async def main() -> None:
    """Reads every sample photo (a few at a time) and prints the accuracy tables."""
    truth_file = SAMPLES / "truth.json"
    if not truth_file.exists():
        sys.exit("No sample photos: run  python scripts/make_sample_ecards.py  first.")
    truth = json.loads(truth_file.read_text(encoding="utf-8"))
    photos = sorted(SAMPLES.glob("*.png"))
    print(f"Reading {len(photos)} photos (blur threshold {BLUR_THRESHOLD:.0f}, "
          f"confidence threshold {CONFIDENCE_THRESHOLD}) ...\n")

    gate = asyncio.Semaphore(PARALLEL)
    rows = await asyncio.gather(*(read_one(p, truth, gate) for p in photos))

    (SAMPLES / "accuracy.json").write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")
    print(tables(rows))
    print("\nEvery reading: samples/ecards/accuracy.json")


if __name__ == "__main__":
    asyncio.run(main())
