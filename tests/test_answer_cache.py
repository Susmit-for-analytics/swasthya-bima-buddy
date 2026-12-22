"""Checks the Policy Expert's answer cache. No model, embedding or database calls.

Run:
    pytest tests/test_answer_cache.py -v
"""

import asyncio
from types import SimpleNamespace

import pytest
from google.adk.models import LlmResponse
from google.genai import types

from bima_buddy import answer_cache
from bima_buddy.answer_cache import language_of, plan_of, question_of
from bima_buddy.policy_expert import policy_expert

ASK = "Reply in Hindi. Care Supreme: room rent limit kya hai?"
ANSWER = "Room rent ki koi limit nahi hai.\nSource: Care Health Insurance, Care Supreme, clause 3.1"


def _ctx(text: str):
    return SimpleNamespace(user_content=types.Content(role="user", parts=[types.Part(text=text)]))


def _reply(text: str, partial: bool = False) -> LlmResponse:
    return LlmResponse(content=types.Content(role="model", parts=[types.Part(text=text)]), partial=partial)


def _ask_and_answer(request: str, reply: LlmResponse):
    """One Policy Expert call: cache lookup, then (on a miss) the model's reply is saved."""

    async def run():
        ctx = _ctx(request)
        hit = await answer_cache.answer_from_cache(ctx)
        if hit is None:
            await answer_cache.save_to_cache(ctx, reply)
            await answer_cache.wait_for_saves()
        return hit

    return asyncio.run(run())


@pytest.fixture
def fake_db(monkeypatch):
    """Embedding and database replaced by a list in memory."""
    saved = []

    async def embed(text):
        return [0.1] * answer_cache.DIMENSIONS

    async def lookup(plan, language, embedding):
        for row in saved:
            if row["plan"] == plan and row["language"] == language:
                return row["answer"], 0.95
        return None, 0.0

    async def store(plan, language, question, embedding, answer):
        saved.append({"plan": plan, "language": language, "question": question, "answer": answer})

    monkeypatch.setattr(answer_cache, "embed", embed)
    monkeypatch.setattr(answer_cache, "lookup", lookup)
    monkeypatch.setattr(answer_cache, "store", store)
    answer_cache._lookups.clear()
    return saved


def test_reply_language_is_read_from_the_prefix():
    assert language_of("Reply in Bengali. ICICI AdvantEdge: co-pay?") == "Bengali"
    assert language_of("reply in hinglish: SBI room rent?") == "Hinglish"
    assert language_of("Care Supreme: room rent?") is None  # no prefix, no cache
    assert question_of(ASK) == "room rent limit kya hai?"
    # The plan is an exact filter, so it is left out of the question (and its vector).
    assert question_of("Reply in English. Care Health Insurance Ltd, Care Supreme: co-pay?") == "co-pay?"
    assert question_of("Reply in English. co-pay in Care Supreme?") == "co-pay in Care Supreme?"


def test_exactly_one_plan_must_be_named():
    assert plan_of("Care Health Insurance Care Supreme: co-pay?") == "care_supreme"
    assert plan_of("ICICI Lombard Health AdvantEdge: cataract?") == "icici_health_advantedge"
    assert plan_of("Aditya Birla Activ Health: maternity?") == "aditya_birla_activ_health"
    assert plan_of("National Insurance National Mediclaim: ICU?") == "national_mediclaim"
    assert plan_of("SBI General Retail Health: AYUSH?") == "sbi_retail_health"
    assert plan_of("New India Mediclaim: co-pay?") is None  # not in the data store
    assert plan_of("Is Care Supreme better than SBI Retail Health?") is None  # two plans
    assert plan_of("Swasthya: what is the advantage of cashless?") is None


def test_policy_expert_has_the_cache_callbacks():
    assert policy_expert.before_agent_callback is answer_cache.answer_from_cache
    assert policy_expert.after_model_callback is answer_cache.save_to_cache


def test_first_ask_is_saved_and_second_ask_is_a_hit(fake_db):
    assert _ask_and_answer(ASK, _reply(ANSWER)) is None  # miss: the agent searches
    assert len(fake_db) == 1
    assert fake_db[0]["plan"] == "care_supreme" and fake_db[0]["language"] == "Hindi"
    assert fake_db[0]["question"] == "room rent limit kya hai?"

    hit = asyncio.run(answer_cache.answer_from_cache(_ctx("Reply in Hindi. Care Supreme ka room rent kitna?")))
    assert hit.role == "model" and hit.parts[0].text == ANSWER


def test_other_reply_language_is_not_a_hit(fake_db):
    fake_db.append({"plan": "care_supreme", "language": "Hindi", "question": "q", "answer": ANSWER})
    assert asyncio.run(answer_cache.answer_from_cache(_ctx("Reply in Bengali. Care Supreme: room rent?"))) is None


def test_only_finished_answers_with_a_source_are_saved(fake_db):
    _ask_and_answer(ASK, _reply(ANSWER, partial=True))  # still streaming
    _ask_and_answer(ASK, _reply("The policy wording I have does not say this."))  # no clause
    assert fake_db == []


def test_cache_off_or_no_language_skips_it(fake_db, monkeypatch):
    calls = []

    async def embed(text):
        calls.append(text)
        return [0.1] * answer_cache.DIMENSIONS

    monkeypatch.setattr(answer_cache, "embed", embed)
    assert asyncio.run(answer_cache.answer_from_cache(_ctx("Care Supreme: room rent?"))) is None
    monkeypatch.setenv("ANSWER_CACHE", "off")
    answer_cache.get_settings.cache_clear()
    try:
        assert asyncio.run(answer_cache.answer_from_cache(_ctx(ASK))) is None
    finally:
        monkeypatch.delenv("ANSWER_CACHE")
        answer_cache.get_settings.cache_clear()
    assert calls == []  # no embedding call either time


def test_a_broken_database_does_not_stop_the_answer(fake_db, monkeypatch, capsys):
    async def broken(*args):
        raise ConnectionError("Cloud SQL down")

    monkeypatch.setattr(answer_cache, "lookup", broken)
    assert asyncio.run(answer_cache.answer_from_cache(_ctx(ASK))) is None  # the agent answers as usual
    assert '"answer_cache": "error"' in capsys.readouterr().out


def test_vector_text_form():
    assert answer_cache._as_vector([0.5, -0.25, 1e-8]) == "[0.5,-0.25,1e-08]"


def test_a_slow_lookup_does_not_hold_up_the_question(fake_db, monkeypatch, capsys):
    async def slow_embed(text):
        await asyncio.sleep(0.2)  # a cold start
        return [0.1] * answer_cache.DIMENSIONS

    monkeypatch.setattr(answer_cache, "embed", slow_embed)
    monkeypatch.setenv("CACHE_WAIT_SECONDS", "0.05")
    answer_cache.get_settings.cache_clear()

    try:
        # The search starts after 0.05 s; its answer comes before the lookup ends.
        assert _ask_and_answer(ASK, _reply(ANSWER)) is None
    finally:
        monkeypatch.delenv("CACHE_WAIT_SECONDS")
        answer_cache.get_settings.cache_clear()
    assert '"answer_cache": "too_slow"' in capsys.readouterr().out
    assert len(fake_db) == 1  # still saved, once the slow lookup finished
