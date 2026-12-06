"""Checks the e-card reader's blur check and format checks. No model calls.

The cards are drawn in memory by scripts/make_sample_ecards.py, so the tests
need no image files.

Run:
    pytest tests/test_ecard.py -v
"""

import datetime as dt
import io

import pytest

from bima_buddy.tools.ecard import (
    BLUR_THRESHOLD,
    check_ecard,
    parse_date,
    parse_rupees,
    blur_score,
)
from scripts.make_sample_ecards import SAMPLE_CARDS, draw_card, variants

TODAY = dt.date(2026, 12, 5)


def _png(img) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture(scope="module")
def photos():
    """The five photo conditions of one sample card, as PNG bytes."""
    return {name: _png(img) for name, img in variants(draw_card(SAMPLE_CARDS["care_supreme"])).items()}


# --- blur check -------------------------------------------------------------


def test_readable_photos_pass_the_blur_check(photos):
    for condition in ("sharp", "tilt", "dark", "blur", "glare", "shake", "small"):
        assert blur_score(photos[condition]) >= BLUR_THRESHOLD, condition


def test_heavily_blurred_photo_is_refused(photos):
    assert blur_score(photos["heavy_blur"]) < BLUR_THRESHOLD


def test_dark_photo_scores_like_a_sharp_one(photos):
    # Contrast is stretched first, so low light alone never counts as blur.
    assert blur_score(photos["dark"]) > 0.7 * blur_score(photos["sharp"])


# --- parsing ----------------------------------------------------------------


@pytest.mark.parametrize(
    "text, rupees",
    [
        ("5,00,000", 500_000),
        ("Rs. 5,00,000", 500_000),
        ("₹ 10,00,000", 1_000_000),
        ("5 Lakh", 500_000),
        ("7.5 lakhs", 750_000),
        ("10 L", 1_000_000),
        ("1 Crore", 10_000_000),
        ("INR 300000", 300_000),
        ("not printed", None),
    ],
)
def test_parse_rupees(text, rupees):
    assert parse_rupees(text) == rupees


@pytest.mark.parametrize(
    "text, date",
    [
        ("31/03/2027", dt.date(2027, 3, 31)),
        ("31-03-2027", dt.date(2027, 3, 31)),
        ("31-Mar-2027", dt.date(2027, 3, 31)),
        ("31 March 2027", dt.date(2027, 3, 31)),
        ("2027-03-31", dt.date(2027, 3, 31)),
        ("31/13/2027", None),
    ],
)
def test_parse_date(text, date):
    assert parse_date(text) == date


# --- format checks and what to read back --------------------------------------


def _fields(values: dict, confidence: float = 0.98, **overrides) -> dict:
    """Builds extract_ecard()-shaped output from plain values."""
    fields = {k: {"value": v, "confidence": confidence} for k, v in values.items()}
    for k, v in overrides.items():
        fields[k] = v
    return fields


def test_clean_card_needs_no_read_back():
    result = check_ecard(_fields(SAMPLE_CARDS["care_supreme"]), today=TODAY)
    assert result["problems"] == {}
    assert result["please_confirm"] == []
    assert result["sum_insured_rupees"] == 500_000
    assert result["card"]["insurer"] == "Care Health Insurance Ltd"


def test_low_confidence_field_is_read_back():
    fields = _fields(
        SAMPLE_CARDS["care_supreme"],
        policy_number={"value": "SMP7I234567", "confidence": 0.6},
    )
    result = check_ecard(fields, today=TODAY)
    assert result["please_confirm"] == ["policy_number"]


def test_small_photo_reads_back_the_id_fields():
    # Found by scripts/ecard_accuracy.py: at 320 px Gemini read "SMP..." as
    # "5MP..." with high confidence. On small photos IDs are always confirmed.
    result = check_ecard(_fields(SAMPLE_CARDS["care_supreme"]), today=TODAY, small_photo=True)
    assert result["please_confirm"] == ["policy_number", "member_id"]


def test_read_photo_treats_a_small_photo_as_small(photos, monkeypatch):
    from bima_buddy.tools import ecard

    async def fake_extract(image_bytes, mime_type):
        return _fields(SAMPLE_CARDS["care_supreme"])

    monkeypatch.setattr(ecard, "extract_ecard", fake_extract)
    assert _run(ecard.read_photo(photos["sharp"], "image/png"))["please_confirm"] == []
    assert _run(ecard.read_photo(photos["small"], "image/png"))["please_confirm"] == ["policy_number", "member_id"]


def test_expired_policy_is_flagged():
    fields = _fields(SAMPLE_CARDS["care_supreme"], valid_to={"value": "31/03/2026", "confidence": 0.99})
    result = check_ecard(fields, today=TODAY)
    assert result["problems"]["valid_to"] == "the policy looks expired"
    assert "valid_to" in result["please_confirm"]


def test_missing_required_field_and_odd_amount_are_flagged():
    fields = _fields(
        SAMPLE_CARDS["care_supreme"],
        member_name={"value": None, "confidence": 1.0},
        sum_insured={"value": "500", "confidence": 0.95},
    )
    result = check_ecard(fields, today=TODAY)
    assert result["problems"]["member_name"] == "not found on the card"
    assert result["problems"]["sum_insured"] == "not a usual sum insured amount"
    assert {"member_name", "sum_insured"} <= set(result["please_confirm"])


# --- the voice agent's tools -------------------------------------------------


class _FakeToolContext:
    """Just enough of ADK's ToolContext: an artifact store and session state."""

    def __init__(self, photo: bytes | None = None, mime: str = "image/png"):
        from google.genai import types

        self.state = {}
        self._artifacts = {}
        if photo is not None:
            self._artifacts["ecard"] = types.Part.from_bytes(data=photo, mime_type=mime)

    async def load_artifact(self, filename, version=None):
        return self._artifacts.get(filename)


def _run(coro):
    import asyncio

    return asyncio.run(coro)


def test_read_ecard_without_upload_asks_for_one():
    from bima_buddy.tools.ecard import read_ecard

    result = _run(read_ecard(_FakeToolContext()))
    assert result["status"] == "error"
    assert "paperclip" in result["ask_caller"].lower()


def test_read_ecard_refuses_blurry_photo_without_calling_gemini(photos, monkeypatch):
    from bima_buddy.tools import ecard

    async def must_not_be_called(*args, **kwargs):
        raise AssertionError("Gemini was called for a blurry photo")

    monkeypatch.setattr(ecard, "extract_ecard", must_not_be_called)
    result = _run(ecard.read_ecard(_FakeToolContext(photos["heavy_blur"])))
    assert result["status"] == "error"
    assert "retake" in result["ask_caller"].lower() or "again" in result["ask_caller"].lower()


def test_read_ecard_reads_sharp_photo_and_saves_card_to_state(photos, monkeypatch):
    from bima_buddy.tools import ecard

    async def fake_extract(image_bytes, mime_type):
        return _fields(SAMPLE_CARDS["care_supreme"], policy_number={"value": "SMP7I234567", "confidence": 0.6})

    monkeypatch.setattr(ecard, "extract_ecard", fake_extract)
    ctx = _FakeToolContext(photos["sharp"])
    result = _run(ecard.read_ecard(ctx))
    assert result["status"] == "success"
    assert result["please_confirm"] == ["policy_number"]
    assert ctx.state["ecard"]["plan_name"] == "Care Supreme"
    assert ctx.state["ecard"]["sum_insured_rupees"] == 500_000


def test_confirm_ecard_field_saves_the_correction():
    from bima_buddy.tools.ecard import confirm_ecard_field

    ctx = _FakeToolContext()
    ctx.state["ecard"] = {"policy_number": "SMP7I234567"}
    result = confirm_ecard_field("policy_number", "SMP71234567", ctx)
    assert result["status"] == "success"
    assert ctx.state["ecard"]["policy_number"] == "SMP71234567"
    assert ctx.state["ecard_confirmed"] == ["policy_number"]
    assert confirm_ecard_field("favourite_colour", "blue", ctx)["status"] == "error"


def test_voice_agent_has_the_ecard_tools():
    from bima_buddy.agent import root_agent

    names = {getattr(t, "__name__", getattr(t, "name", None)) for t in root_agent.tools}
    assert {"read_ecard", "confirm_ecard_field", "estimate_out_of_pocket", "policy_expert"} <= names


# --- the chat upload callback ------------------------------------------------


class _FakeCallbackContext(_FakeToolContext):
    """Just enough of ADK's CallbackContext: the chat message, artifacts, state."""

    def __init__(self, parts):
        from google.genai import types

        super().__init__()
        self.user_content = types.Content(role="user", parts=parts) if parts is not None else None

    async def save_artifact(self, filename, artifact, custom_metadata=None):
        self._artifacts[filename] = artifact
        return 0


def test_callback_lets_voice_calls_through():
    from bima_buddy.callbacks import handle_chat_upload

    assert _run(handle_chat_upload(_FakeCallbackContext(None))) is None


def test_callback_answers_text_only_chat_message():
    from google.genai import types

    from bima_buddy.callbacks import VOICE_ONLY_REPLY, handle_chat_upload

    reply = _run(handle_chat_upload(_FakeCallbackContext([types.Part(text="hello")])))
    assert reply.parts[0].text == VOICE_ONLY_REPLY


def test_callback_saves_attached_photo_and_replies_with_the_card(photos, monkeypatch):
    from google.genai import types

    from bima_buddy import callbacks
    from bima_buddy.tools import ecard

    async def fake_extract(image_bytes, mime_type):
        return _fields(SAMPLE_CARDS["care_supreme"], policy_number={"value": "SMP7I234567", "confidence": 0.6})

    monkeypatch.setattr(ecard, "extract_ecard", fake_extract)
    ctx = _FakeCallbackContext([types.Part.from_bytes(data=photos["sharp"], mime_type="image/png")])
    reply = _run(callbacks.handle_chat_upload(ctx)).parts[0].text

    assert ctx._artifacts["ecard"].inline_data.data == photos["sharp"]  # read_ecard will find it
    assert "Plan: Care Supreme" in reply
    assert "Policy number: SMP7I234567  (please confirm" in reply
    assert ctx.state["ecard"]["sum_insured_rupees"] == 500_000


def test_callback_asks_for_retake_of_blurry_photo(photos):
    from google.genai import types

    from bima_buddy.callbacks import handle_chat_upload

    ctx = _FakeCallbackContext([types.Part.from_bytes(data=photos["heavy_blur"], mime_type="image/png")])
    reply = _run(handle_chat_upload(ctx)).parts[0].text
    assert "blurry" in reply
    assert "ecard" not in ctx._artifacts  # a blurry retake never replaces a good card
