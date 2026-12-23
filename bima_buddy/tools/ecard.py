"""E-card reader: turns a photo of the policy e-card into checked fields.

Three stages, cheapest first:
  1. Blur check (Pillow, no model call). A blurry photo is refused at once,
     with advice for the retake, so we never guess digits from a smudge.
  2. Extraction with Gemini 3.8 Flash structured output: every field comes
     with the model's confidence (0 to 1).
  3. Format checks in plain code: sum insured is a sane amount, dates parse
     and the policy is not expired, the policy number looks like one; on a
     small photo the policy number and member ID are always read back.
Fields with low confidence or a failed check go into `please_confirm`, and
the voice agent reads them back for the caller to confirm or correct.

The family attaches the photo in the adk web chat (paperclip button). The
agent's before_agent_callback (bima_buddy/callbacks.py) saves it as the
session artifact "ecard" (ECARD_ARTIFACT) and replies in the chat with what
it read; on the call, read_ecard reads the same artifact.

Try it on a file without the voice agent:
    python -m bima_buddy.tools.ecard samples/ecards/care_supreme_sharp.png
"""

import datetime as dt
import io
import re
from functools import cache

from google.adk.tools import ToolContext
from google.genai import types
from PIL import Image, ImageFilter, ImageOps, ImageStat
from pydantic import BaseModel, Field

from ..config import get_settings
from ..models import vision_model
from ..prompts import ECARD_EXTRACTION_PROMPT

# Name of the session artifact that holds the uploaded e-card photo.
ECARD_ARTIFACT = "ecard"

# Edge variance below this means "too blurry to read at all". Measured on the
# sample cards (scripts/make_sample_ecards.py): sharp, tilted and dark photos
# score 700 to 1,000; blur radius 2 (blurry but readable) about 37; blur
# radius 4 (unreadable) about 5. Borderline photos pass on to Gemini, whose
# per-field confidence decides what is read back to the caller.
BLUR_THRESHOLD = 30.0

# Fields the model is less sure of than this are read back to the caller.
CONFIDENCE_THRESHOLD = 0.85

IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/heic", "image/heif"}

# Fields we need before we can help with a claim.
REQUIRED = ("insurer", "policy_number", "member_name", "sum_insured")

# Photos narrower than this are "small" (card far away, or a compressed
# thumbnail). On small photos Gemini can mix up look-alike characters (S and
# 5, O and 0) and still be confident: the accuracy test
# (scripts/ecard_accuracy.py) found "SMP71234567" read as "5MP71234567" at
# 320 px. So on a small photo the ID fields are always read back.
MIN_PHOTO_WIDTH = 800
ID_FIELDS = ("policy_number", "member_id")


# ---------------------------------------------------------------------------
# 1. Blur check
# ---------------------------------------------------------------------------


def blur_score(image_bytes: bytes) -> float:
    """Returns how sharp a photo is: the variance of its edges.

    The photo is converted to grayscale, scaled to 1000 px wide (so the
    score does not depend on the camera's resolution) and contrast-stretched
    (so a dark photo is not mistaken for a blurry one). A Laplacian filter
    then keeps only edges: a sharp photo has strong edges (high variance), a
    blurry one has soft edges (low variance).

    Args:
        image_bytes: The photo, in any format Pillow can open.

    Returns:
        The edge variance; compare with BLUR_THRESHOLD.
    """
    img = Image.open(io.BytesIO(image_bytes)).convert("L")
    img = img.resize((1000, max(1, round(img.height * 1000 / img.width))))
    img = ImageOps.autocontrast(img, cutoff=1)
    laplacian = ImageFilter.Kernel((3, 3), [0, 1, 0, 1, -4, 1, 0, 1, 0], scale=1, offset=128)
    return ImageStat.Stat(img.filter(laplacian)).var[0]


# ---------------------------------------------------------------------------
# 2. Extraction (Gemini 3.8 Flash, structured output)
# ---------------------------------------------------------------------------


class CardField(BaseModel):
    value: str | None = Field(description="Exactly as printed on the card; null if not on the card.")
    confidence: float = Field(description="0 to 1: how sure you are the value is read correctly.")


class ECard(BaseModel):
    """The fields Gemini reads from an e-card photo, each with a value and a confidence."""
    insurer: CardField = Field(description="Insurance company name.")
    plan_name: CardField = Field(description="Product or plan name, for example 'Care Supreme'.")
    policy_number: CardField
    member_name: CardField = Field(description="Name of the insured person on the card.")
    member_id: CardField = Field(description="Member, customer or card ID, if different from the policy number.")
    sum_insured: CardField = Field(description="Sum insured as printed, for example '5,00,000'.")
    valid_from: CardField = Field(description="Policy start date as printed.")
    valid_to: CardField = Field(description="Policy end or expiry date as printed.")
    tpa_name: CardField = Field(description="Third-party administrator (TPA), if printed.")
    tpa_helpline: CardField = Field(description="Claims or TPA helpline number, if printed.")


@cache
def _vision_client():
    return vision_model().api_client


async def extract_ecard(image_bytes: bytes, mime_type: str) -> dict:
    """Reads the e-card fields from a photo with Gemini 3.8 Flash.

    Returns:
        {field: {"value": str | None, "confidence": float}} for every ECard field.
    """
    response = await _vision_client().aio.models.generate_content(
        model=get_settings().vision_model,
        contents=[types.Part.from_bytes(data=image_bytes, mime_type=mime_type), ECARD_EXTRACTION_PROMPT],
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=ECard,
            temperature=0,
        ),
    )
    return ECard.model_validate_json(response.text).model_dump()


# ---------------------------------------------------------------------------
# 3. Format checks (plain code)
# ---------------------------------------------------------------------------

_DATE_FORMATS = ("%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%d-%b-%Y", "%d %b %Y", "%d %B %Y", "%Y-%m-%d")


def parse_date(text: str) -> dt.date | None:
    """Parses the date formats Indian e-cards use; None if it is not a date."""
    text = text.strip()
    for fmt in _DATE_FORMATS:
        try:
            return dt.datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    return None


def parse_rupees(text: str) -> int | None:
    """Turns '5,00,000', 'Rs. 5 Lakh', '10 L' or '1 Crore' into rupees."""
    t = text.lower().replace(",", "").replace("rs.", "").replace("rs", "").replace("₹", "").replace("inr", "")
    m = re.search(r"(\d+(?:\.\d+)?)\s*(crore|cr|lakhs?|lacs?|l)?\b", t)
    if not m:
        return None
    number = float(m.group(1))
    unit = m.group(2) or ""
    if unit in ("crore", "cr"):
        number *= 10_000_000
    elif unit:
        number *= 100_000
    return int(number)


def check_ecard(fields: dict, today: dt.date | None = None, small_photo: bool = False) -> dict:
    """Checks extracted fields and decides which ones the caller must confirm.

    Args:
        fields: Output of extract_ecard().
        today: Date to check expiry against (for tests); default today.
        small_photo: The photo is narrower than MIN_PHOTO_WIDTH, so the ID
            fields are read back whatever the model's confidence.

    Returns:
        {"card": {field: value}, "sum_insured_rupees": int | None,
         "problems": {field: reason}, "please_confirm": [field, ...]}
    """
    today = today or dt.date.today()
    card = {name: (f.get("value") or None) for name, f in fields.items()}
    problems: dict[str, str] = {}

    for name in REQUIRED:
        if not card.get(name):
            problems[name] = "not found on the card"

    sum_insured = parse_rupees(card["sum_insured"]) if card.get("sum_insured") else None
    if card.get("sum_insured") and not (50_000 <= (sum_insured or 0) <= 100_000_000):
        problems["sum_insured"] = "not a usual sum insured amount"

    if card.get("policy_number") and not re.fullmatch(r"[A-Za-z0-9/\-]{6,30}", card["policy_number"].replace(" ", "")):
        problems["policy_number"] = "does not look like a policy number"

    start = parse_date(card["valid_from"]) if card.get("valid_from") else None
    end = parse_date(card["valid_to"]) if card.get("valid_to") else None
    if card.get("valid_to") and end is None:
        problems["valid_to"] = "not a date"
    elif end and end < today:
        problems["valid_to"] = "the policy looks expired"
    if card.get("valid_from") and start is None:
        problems["valid_from"] = "not a date"
    elif start and end and start >= end:
        problems["valid_from"] = "start date is after the end date"

    if small_photo:
        for name in ID_FIELDS:
            if card.get(name) and name not in problems:
                problems[name] = "the photo is small: check each letter and digit"

    low_confidence = [
        name for name, f in fields.items()
        if f.get("value") and f.get("confidence", 0) < CONFIDENCE_THRESHOLD
    ]
    please_confirm = [n for n in fields if n in problems or n in low_confidence]
    return {
        "card": card,
        "sum_insured_rupees": sum_insured,
        "problems": problems,
        "please_confirm": please_confirm,
    }


# ---------------------------------------------------------------------------
# All three stages together
# ---------------------------------------------------------------------------


async def read_photo(data: bytes, mime: str) -> dict:
    """Runs the blur check, Gemini extraction and format checks on one photo.

    Used by the read_ecard tool (voice) and by the chat upload callback
    (bima_buddy/callbacks.py).

    Returns:
        On success: {"status": "success", "card", "sum_insured_rupees",
        "problems", "please_confirm"} (see check_ecard).
        On error: {"status": "error", "error_message": str, "ask_caller": str}.
    """
    if mime not in IMAGE_TYPES:
        return {
            "status": "error",
            "error_message": f"The upload is {mime}, not a photo.",
            "ask_caller": "Please upload a photo (JPG or PNG) of the e-card.",
        }

    sharpness = blur_score(data)
    if sharpness < BLUR_THRESHOLD:
        return {
            "status": "error",
            "error_message": f"Photo too blurry to read (sharpness {sharpness:.0f}).",
            "ask_caller": (
                "The photo is blurry. Please put the card flat on a table, in good "
                "light without glare, hold the phone steady, and take it again."
            ),
        }

    try:
        fields = await extract_ecard(data, mime)
    except Exception as exc:  # model or network error
        return {
            "status": "error",
            "error_message": f"Could not read the card: {exc}",
            "ask_caller": "I could not read the card just now. Please tell me the insurer, plan and sum insured.",
        }

    width = Image.open(io.BytesIO(data)).width
    return {"status": "success", **check_ecard(fields, small_photo=width < MIN_PHOTO_WIDTH)}


def save_card_to_state(state, result: dict) -> None:
    """Keeps a successful reading in session state for later steps."""
    state["ecard"] = result["card"] | {"sum_insured_rupees": result["sum_insured_rupees"]}
    state["ecard_confirmed"] = []


# ---------------------------------------------------------------------------
# Tools for the voice agent
# ---------------------------------------------------------------------------


async def read_ecard(tool_context: ToolContext) -> dict:
    """Reads the policy e-card photo the family attached in the chat.

    Call this when the caller says they have uploaded, sent or attached a
    photo of the policy e-card (health card). It checks the photo is sharp,
    reads the card, and checks the values.

    Returns:
        On success: {"status": "success", "card": {field: value},
        "sum_insured_rupees": int, "please_confirm": [fields to read back],
        "problems": {field: reason}}.
        On error: {"status": "error", "error_message": str, "ask_caller": str}
        where ask_caller says what to ask the caller to do.
    """
    part = await tool_context.load_artifact(ECARD_ARTIFACT)
    if part is None or part.inline_data is None:
        return {
            "status": "error",
            "error_message": "No e-card photo has been attached in this session.",
            "ask_caller": (
                "Please attach a photo of the e-card in the chat with the paperclip "
                "button, press send, and tell me when it is done."
            ),
        }
    result = await read_photo(part.inline_data.data, part.inline_data.mime_type)
    if result["status"] == "success":
        save_card_to_state(tool_context.state, result)
    return result


def confirm_ecard_field(field: str, value: str, tool_context: ToolContext) -> dict:
    """Saves an e-card field after the caller confirmed or corrected it.

    Call this after reading a field back to the caller: with the same value
    if they said it is right, or with their corrected value.

    Args:
        field: One of the card fields, for example "policy_number" or "sum_insured".
        value: The confirmed or corrected value.

    Returns:
        {"status": "success", "card": {...}} or {"status": "error", "error_message": str}.
    """
    if field not in ECard.model_fields:
        return {"status": "error", "error_message": f"Unknown field '{field}'."}
    card = dict(tool_context.state.get("ecard") or {})
    card[field] = value
    if field == "sum_insured":
        card["sum_insured_rupees"] = parse_rupees(value)
    tool_context.state["ecard"] = card
    tool_context.state["ecard_confirmed"] = sorted(set(tool_context.state.get("ecard_confirmed") or []) | {field})
    return {"status": "success", "card": card}


if __name__ == "__main__":
    import asyncio
    import json
    import mimetypes
    import sys

    path = sys.argv[1]
    raw = open(path, "rb").read()
    score = blur_score(raw)
    print(f"blur score {score:.0f} (threshold {BLUR_THRESHOLD:.0f})")
    if score < BLUR_THRESHOLD:
        print("REFUSED: too blurry to read; the caller is asked to retake the photo.")
    else:
        extracted = asyncio.run(extract_ecard(raw, mimetypes.guess_type(path)[0] or "image/jpeg"))
        print(json.dumps(extracted, indent=2, ensure_ascii=False))
        print(json.dumps(check_ecard(extracted), indent=2, ensure_ascii=False))
