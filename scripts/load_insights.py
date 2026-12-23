"""Loads anonymised conversation records into BigQuery for the Insights agent.

The Insights agent (claims_desk/insights.py) answers insurer questions such
as "which clauses do families misunderstand most?" or "what is the language
mix this week?" from one BigQuery table, `bima_insights.conversations`: one
row per family conversation, with no name, phone, policy number or hospital.

Two sources go into it, marked in the `source` column:
  live       every claim intimation and hand-off Buddy saved in Cloud SQL,
             with the personal fields dropped here, before BigQuery sees them
  synthetic  60 days of made-up history (fixed random seed), so trends,
             forecasts and anomaly checks have enough days to work with. It
             includes one planted spike: on 24 Nov 2026, Bengali callers
             asking about room rent at about three times the usual volume.

It also creates the view `daily_volume` (one row per day and language) for
forecasts and anomaly detection, and gives the app's service account read
access to the dataset (BigQuery Data Viewer on this dataset only).

Run from the project root (your gcloud login needs BigQuery Admin or Owner):
    python scripts/load_insights.py
Re-running replaces the table: it is safe to run again.
"""

import asyncio
import datetime as dt
import hashlib
import random
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from google.cloud import bigquery  # noqa: E402

from bima_buddy import db  # noqa: E402
from bima_buddy.config import get_settings  # noqa: E402

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
SEED = 20261206
HISTORY_DAYS = 60
LAST_DAY = dt.date(2026, 12, 5)  # synthetic history ends the day before the demo
SPIKE_DAY = dt.date(2026, 11, 24)
SERVICE_ACCOUNT = "bima-buddy-sa@{project}.iam.gserviceaccount.com"

PLANS = [  # (insurer, plan, share of conversations)
    ("Care Health Insurance Ltd", "Care Supreme", 0.26),
    ("ICICI Lombard General Insurance", "Health AdvantEdge", 0.22),
    ("Aditya Birla Health Insurance", "Activ Health Platinum Enhanced", 0.18),
    ("National Insurance Co. Ltd", "National Mediclaim Policy", 0.18),
    ("SBI General Insurance", "Retail Health Insurance", 0.16),
]
LANGUAGES = [("Hindi", 0.40), ("Bengali", 0.30), ("Hinglish", 0.18), ("English", 0.12)]

# topic -> (clause name, share, {outcome: probability}, chance the family had it wrong)
# Clause names are the topic headings found in the wordings, not clause numbers.
TOPICS = {
    "room_rent": ("Room rent limit and proportionate deduction", 0.20,
                  {"partly_covered": 0.75, "covered": 0.25}, 0.48),
    "non_payable_items": ("Non-payable items (consumables, gloves, PPE)", 0.10,
                          {"not_covered": 0.70, "partly_covered": 0.30}, 0.55),
    "co_pay": ("Co-payment", 0.08, {"partly_covered": 0.85, "covered": 0.15}, 0.32),
    "pre_existing_disease": ("Pre-existing disease waiting period", 0.10,
                             {"covered": 0.55, "not_covered": 0.45}, 0.38),
    "specific_waiting_period": ("Specific waiting period (cataract, joint replacement, hernia)", 0.07,
                                {"covered": 0.50, "not_covered": 0.50}, 0.30),
    "cosmetic_exclusion": ("Cosmetic or plastic surgery exclusion", 0.04,
                           {"not_covered": 0.85, "covered": 0.15}, 0.22),
    "modern_treatment": ("Modern treatment sub-limits", 0.05,
                         {"partly_covered": 0.70, "covered": 0.30}, 0.30),
    "cashless_vs_reimbursement": ("Cashless and reimbursement claim procedure", 0.12,
                                  {"covered": 1.0}, 0.15),
    "claim_intimation": ("Claim intimation timelines", 0.12, {"covered": 1.0}, 0.10),
    "documents": ("Claim documents checklist", 0.08, {"covered": 1.0}, 0.08),
    "other": ("(not in the policy wording)", 0.04, {"not_in_wording": 1.0}, 0.0),
}
ESTIMATE_TOPICS = {"room_rent", "non_payable_items", "co_pay", "modern_treatment"}
HANDOFF_PRIORITY = {"distress": "urgent", "asked_for_human": "high", "denial_risk": "high",
                    "not_in_wording": "normal", "unclear_ecard": "normal", "tool_errors": "normal"}

SCHEMA = [
    bigquery.SchemaField("conversation_id", "STRING", description="Random ID; not linked to any person"),
    bigquery.SchemaField("started_at", "TIMESTAMP", description="When the conversation started (UTC)"),
    bigquery.SchemaField("day", "DATE", description="Day of the conversation, India time"),
    bigquery.SchemaField("source", "STRING", description="live = saved by Buddy; synthetic = made-up demo history"),
    bigquery.SchemaField("language", "STRING", description="Hindi, Bengali, Hinglish or English"),
    bigquery.SchemaField("insurer", "STRING"),
    bigquery.SchemaField("plan_name", "STRING"),
    bigquery.SchemaField("topic", "STRING", description="Main question topic, e.g. room_rent, co_pay"),
    bigquery.SchemaField("clause", "STRING", description="Policy clause the answer came from"),
    bigquery.SchemaField("coverage_outcome", "STRING",
                         description="covered, partly_covered, not_covered or not_in_wording"),
    bigquery.SchemaField("misunderstood", "BOOL",
                         description="The family believed something the wording does not say"),
    bigquery.SchemaField("estimate_inr", "INT64", description="Out-of-pocket estimate given, in rupees"),
    bigquery.SchemaField("claim_intimated", "BOOL", description="Claim intimation raised after a spoken yes"),
    bigquery.SchemaField("handoff_reason", "STRING",
                         description="distress, asked_for_human, denial_risk, not_in_wording, unclear_ecard, "
                                     "tool_errors; NULL if no hand-off"),
    bigquery.SchemaField("handoff_priority", "STRING", description="urgent, high or normal"),
    bigquery.SchemaField("minutes", "FLOAT64", description="Voice minutes"),
    bigquery.SchemaField("resolved_first_contact", "BOOL", description="Resolved without a hand-off or a repeat call"),
]


def _pick(rng: random.Random, weighted: list[tuple]) -> tuple:
    return rng.choices(weighted, weights=[w[-1] for w in weighted])[0]


def _pick_outcome(rng: random.Random, outcomes: dict[str, float]) -> str:
    return rng.choices(list(outcomes), weights=list(outcomes.values()))[0]


def _row(rng: random.Random, started: dt.datetime, language: str, plan: tuple, topic: str) -> dict:
    """One synthetic conversation record: topic, outcome, hand-off, amounts, all random but realistic."""
    clause, _, outcomes, wrong_chance = TOPICS[topic]
    outcome = _pick_outcome(rng, outcomes)
    misunderstood = rng.random() < wrong_chance

    handoff = None
    if outcome == "not_in_wording" and rng.random() < 0.6:
        handoff = "not_in_wording"
    elif outcome == "not_covered" and rng.random() < 0.45:
        handoff = "denial_risk"
    elif rng.random() < 0.04:
        handoff = "distress"
    elif rng.random() < 0.05:
        handoff = "asked_for_human"
    elif rng.random() < 0.02:
        handoff = "unclear_ecard"

    minutes = round(min(25.0, rng.lognormvariate(1.7, 0.45) * (1.12 if language == "Bengali" else 1.0)), 1)
    resolved = handoff is None and rng.random() < (0.70 if misunderstood else 0.90)
    return {
        "conversation_id": hashlib.sha256(f"{SEED}{started.isoformat()}{rng.random()}".encode()).hexdigest()[:16],
        "started_at": started.astimezone(dt.timezone.utc).isoformat(),
        "day": started.astimezone(IST).date().isoformat(),
        "source": "synthetic",
        "language": language,
        "insurer": plan[0],
        "plan_name": plan[1],
        "topic": topic,
        "clause": clause,
        "coverage_outcome": outcome,
        "misunderstood": misunderstood,
        "estimate_inr": rng.randrange(5_000, 60_000, 500) if topic in ESTIMATE_TOPICS else None,
        "claim_intimated": rng.random() < (0.45 if topic in ESTIMATE_TOPICS | {"claim_intimation"} else 0.20),
        "handoff_reason": handoff,
        "handoff_priority": HANDOFF_PRIORITY.get(handoff),
        "minutes": minutes,
        "resolved_first_contact": resolved,
    }


def synthetic_history() -> list[dict]:
    """60 days of made-up conversations, the same every run (fixed seed)."""
    rng = random.Random(SEED)
    topics = [(name, spec[1]) for name, spec in TOPICS.items()]
    rows = []
    for back in range(HISTORY_DAYS - 1, -1, -1):
        day = LAST_DAY - dt.timedelta(days=back)
        growth = 1 + 0.6 * (HISTORY_DAYS - back) / HISTORY_DAYS  # pilot hospitals onboarding
        weekend = 0.75 if day.weekday() >= 5 else 1.0
        count = max(5, round(rng.gauss(16 * growth * weekend, 2.5)))
        for _ in range(count):
            started = dt.datetime.combine(day, dt.time(rng.randint(7, 22), rng.randint(0, 59)), IST)
            rows.append(_row(rng, started, _pick(rng, LANGUAGES)[0], _pick(rng, PLANS), _pick(rng, topics)[0]))
        if day == SPIKE_DAY:  # the planted anomaly: Bengali room-rent questions
            for _ in range(3 * count // 2):
                started = dt.datetime.combine(day, dt.time(rng.randint(9, 20), rng.randint(0, 59)), IST)
                rows.append(_row(rng, started, "Bengali", _pick(rng, PLANS), "room_rent"))
    return rows


def _language_of(text: str) -> str:
    """Bengali or Hindi by the script of the text, else Hinglish."""
    if re.search(r"[ঀ-৿]", text or ""):
        return "Bengali"
    if re.search(r"[ऀ-ॿ]", text or ""):
        return "Hindi"
    return "Hinglish"


HANDOFF_TOPIC = {"denial_risk": "cosmetic_exclusion", "not_in_wording": "other"}


async def live_rows() -> list[dict]:
    """Claims and hand-offs from Cloud SQL, without names, phones, policy numbers or hospitals."""
    try:
        claims = await db.latest_claims(500)
        handoffs = await db.latest_handoffs(500, include_closed=True)
    finally:
        await db.close()

    rows = []
    for c in claims:
        started = c["created_at"]
        rows.append({
            "conversation_id": hashlib.sha256(f"claim{c['id']}".encode()).hexdigest()[:16],
            "started_at": started.astimezone(dt.timezone.utc).isoformat(),
            "day": started.astimezone(IST).date().isoformat(),
            "source": "live", "language": _language_of(c["caller_said"]),
            "insurer": c["insurer"], "plan_name": c["plan_name"],
            "topic": "claim_intimation", "clause": TOPICS["claim_intimation"][0],
            "coverage_outcome": "covered", "misunderstood": None, "estimate_inr": None,
            "claim_intimated": True, "handoff_reason": None, "handoff_priority": None,
            "minutes": None, "resolved_first_contact": True,
        })
    for h in handoffs:
        started = h["created_at"]
        card = (h.get("context") or {}).get("ecard") or {}
        topic = HANDOFF_TOPIC.get(h["reason"], "other")
        rows.append({
            "conversation_id": hashlib.sha256(f"handoff{h['id']}".encode()).hexdigest()[:16],
            "started_at": started.astimezone(dt.timezone.utc).isoformat(),
            "day": started.astimezone(IST).date().isoformat(),
            "source": "live", "language": h["language"],
            "insurer": card.get("insurer"), "plan_name": card.get("plan_name"),
            "topic": topic, "clause": TOPICS[topic][0],
            "coverage_outcome": "not_covered" if h["reason"] == "denial_risk" else None,
            "misunderstood": None, "estimate_inr": None, "claim_intimated": False,
            "handoff_reason": h["reason"], "handoff_priority": h["priority"],
            "minutes": None, "resolved_first_contact": False,
        })
    return rows


DAILY_VIEW = """
CREATE OR REPLACE VIEW `{dataset}.daily_volume`
OPTIONS (description = "Conversations per day and language, for forecasts and anomaly checks") AS
SELECT
  TIMESTAMP(day) AS day_ts,
  day,
  language,
  COUNT(*) AS conversations,
  COUNTIF(topic = 'room_rent') AS room_rent_questions,
  COUNTIF(handoff_reason IS NOT NULL) AS handoffs,
  COUNTIF(claim_intimated) AS claims_intimated,
  ROUND(AVG(IF(resolved_first_contact, 1, 0)), 3) AS first_contact_resolution
FROM `{dataset}.conversations`
GROUP BY day, language
"""


def main() -> None:
    """Creates the BigQuery dataset and tables and loads synthetic plus anonymised live conversations."""
    settings = get_settings()
    project = settings.project
    dataset_id = f"{project}.{settings.insights_dataset}"
    client = bigquery.Client(project=project, location=settings.insights_location)

    dataset = bigquery.Dataset(dataset_id)
    dataset.location = settings.insights_location
    dataset.description = ("Swasthya-Bima Buddy: anonymised conversation records for the Insights "
                           "agent. No names, phones, policy numbers or hospitals.")
    dataset = client.create_dataset(dataset, exists_ok=True)
    print(f"dataset {dataset_id} ({dataset.location})")

    rows = synthetic_history()
    live = asyncio.run(live_rows())
    print(f"rows: {len(rows)} synthetic + {len(live)} live (from Cloud SQL)")

    table = bigquery.Table(f"{dataset_id}.conversations", schema=SCHEMA)
    table.description = "One row per family conversation with Buddy, anonymised."
    client.delete_table(table, not_found_ok=True)
    client.create_table(table)
    job = client.load_table_from_json(
        rows + live, table,
        job_config=bigquery.LoadJobConfig(schema=SCHEMA, write_disposition="WRITE_TRUNCATE"),
    )
    job.result()
    print(f"loaded {client.get_table(table).num_rows} rows into {dataset_id}.conversations")

    client.query(DAILY_VIEW.format(dataset=dataset_id)).result()
    print(f"view {dataset_id}.daily_volume")

    reader = SERVICE_ACCOUNT.format(project=project)
    entries = list(dataset.access_entries)
    if not any(e.entity_id == reader and e.role == "READER" for e in entries):
        entries.append(bigquery.AccessEntry("READER", "userByEmail", reader))
        dataset.access_entries = entries
        client.update_dataset(dataset, ["access_entries"])
    print(f"read access on the dataset: {reader}")


if __name__ == "__main__":
    main()
