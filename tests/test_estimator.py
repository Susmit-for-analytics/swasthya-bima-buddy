# Author: Susmit Banerjee
# Date: 2026-12-04

"""Unit tests for the estimator tool. No model calls.

Run from the project root:
    pytest tests -v
"""

from bima_buddy.tools.estimator import estimate_out_of_pocket


def test_private_room_over_limit_matches_deck_example():
    # SI 5L with a 1% limit = 5,000/day; room is 6,000/day for 4 days.
    r = estimate_out_of_pocket(
        sum_insured=500000,
        room_rent_actual_per_day=6000,
        days=4,
        associated_charges=120000,
        non_associated_charges=30000,
    )
    assert r["status"] == "success"
    assert r["eligible_room_rent_per_day"] == 5000
    assert r["proportionate_ratio_pct"] == 83.3
    assert r["room_rent_excess"] == 4000
    assert r["proportionate_deduction"] == 20000
    assert r["family_pays_estimate"] == 24000


def test_room_within_limit_has_no_deduction():
    r = estimate_out_of_pocket(500000, 4000, 3, 60000)
    assert r["status"] == "success"
    assert r["family_pays_estimate"] == 0


def test_copay_is_applied():
    r = estimate_out_of_pocket(500000, 4000, 2, 50000, copay_pct=10)
    assert r["copay_amount"] == 5800
    assert r["family_pays_estimate"] == 5800


def test_fixed_cap_wins_when_lower_than_percentage():
    r = estimate_out_of_pocket(1000000, 8000, 2, 40000, room_rent_cap_per_day=5000)
    assert r["eligible_room_rent_per_day"] == 5000


def test_missing_room_rent_returns_error():
    r = estimate_out_of_pocket(500000, 0, 3, 60000)
    assert r["status"] == "error"


def test_negative_values_return_error():
    r = estimate_out_of_pocket(500000, 6000, 3, -100)
    assert r["status"] == "error"
    assert "associated_charges" in r["error_message"]
