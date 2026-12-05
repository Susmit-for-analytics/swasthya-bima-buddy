# Author: Susmit Banerjee
# Date: 2026-12-04

"""Out-of-pocket estimator for Indian health-insurance claims.

Deterministic on purpose: the model never does this arithmetic itself. It
collects the numbers by voice, calls this tool, and reads the result back.
Room-rent limits and co-pay come from the policy wording; in a later step the
Policy Expert agent supplies them instead of the family.

The result is an estimate. The insurer or TPA decides the final settlement.
"""


def estimate_out_of_pocket(
    sum_insured: float,
    room_rent_actual_per_day: float,
    days: int,
    associated_charges: float,
    non_associated_charges: float = 0.0,
    room_rent_limit_pct_of_si: float = 1.0,
    room_rent_cap_per_day: float = 0.0,
    copay_pct: float = 0.0,
) -> dict:
    """Estimates how much of a hospital bill the family may have to pay.

    Use this whenever the family asks how much they will need to pay, or
    mentions their room type or room rent. Never calculate amounts yourself.

    Args:
        sum_insured: Policy sum insured in rupees, for example 500000.
        room_rent_actual_per_day: Room rent the hospital charges per day.
        days: Number of days in hospital, expected or actual.
        associated_charges: Bill items that scale with room category (doctor
            fees, nursing, ICU or OT charges), in rupees.
        non_associated_charges: Items not linked to room category (medicines,
            implants, consumables), in rupees.
        room_rent_limit_pct_of_si: Room-rent limit per day as a percentage of
            sum insured, for example 1.0 for 1%. Use 0 if there is no limit.
        room_rent_cap_per_day: Fixed room-rent cap per day in rupees, if the
            policy states one. Use 0 if not applicable.
        copay_pct: Co-payment percentage from the policy, for example 10.

    Returns:
        A dict with `status` "success" and the estimate breakdown, or
        `status` "error" with `error_message` when an input is invalid.
    """
    numbers = {
        "sum_insured": sum_insured,
        "room_rent_actual_per_day": room_rent_actual_per_day,
        "associated_charges": associated_charges,
        "non_associated_charges": non_associated_charges,
        "room_rent_limit_pct_of_si": room_rent_limit_pct_of_si,
        "room_rent_cap_per_day": room_rent_cap_per_day,
        "copay_pct": copay_pct,
    }
    negative = [name for name, value in numbers.items() if value < 0]
    if negative:
        return {
            "status": "error",
            "error_message": f"These values cannot be negative: {', '.join(negative)}.",
        }
    if sum_insured <= 0 or room_rent_actual_per_day <= 0:
        return {
            "status": "error",
            "error_message": "Ask the family for the sum insured and the room rent per day.",
        }
    if copay_pct > 100:
        return {"status": "error", "error_message": "Co-pay cannot exceed 100%."}

    days = max(int(days), 1)
    limits = []
    if room_rent_limit_pct_of_si > 0:
        limits.append(sum_insured * room_rent_limit_pct_of_si / 100.0)
    if room_rent_cap_per_day > 0:
        limits.append(room_rent_cap_per_day)
    eligible_room = min(limits) if limits else room_rent_actual_per_day

    total_bill = room_rent_actual_per_day * days + associated_charges + non_associated_charges

    # Proportionate deduction: if the room costs more than the eligible limit,
    # charges linked to room category are paid only in the same proportion.
    ratio = eligible_room / room_rent_actual_per_day if room_rent_actual_per_day > eligible_room else 1.0
    room_excess = max(room_rent_actual_per_day - eligible_room, 0) * days
    proportionate_deduction = associated_charges * (1 - ratio)

    admissible = total_bill - room_excess - proportionate_deduction
    copay = admissible * copay_pct / 100.0
    insurer_pays = min(admissible - copay, sum_insured)
    family_pays = total_bill - insurer_pays

    return {
        "status": "success",
        "eligible_room_rent_per_day": round(eligible_room),
        "proportionate_ratio_pct": round(ratio * 100, 1),
        "room_rent_excess": round(room_excess),
        "proportionate_deduction": round(proportionate_deduction),
        "copay_amount": round(copay),
        "total_bill": round(total_bill),
        "insurer_pays_estimate": round(insurer_pays),
        "family_pays_estimate": round(family_pays),
        "note": "Estimate only. The insurer or TPA decides the final amount.",
    }
