"""Tests for the family's own documents: chunking, hybrid search, answers, upload.

No model, no database, no Docling: those are replaced by fakes.
Run: pytest tests/test_family_docs.py -v
"""

import asyncio
import base64
from types import SimpleNamespace

from fastapi.testclient import TestClient
from google.genai import types

from bima_buddy import callbacks, family_docs
from bima_buddy.tools import my_document
from doc_ingest import chunking
from doc_ingest.main import app as ingest_app

SESSION = "f230cc18-ea78-4c17-a0fc-3ca9beeb5159"


def test_parents_stay_on_their_page_and_children_inside_their_parent():
    page_1 = "Room rent is limited to 1% of the sum insured per day.\n\n" + "General conditions apply. " * 120
    pages = [(1, page_1), (2, "Co-payment: 20% for insured persons above 60 years.")]
    parents = chunking.parents_and_children(pages)
    assert {p["page"] for p in parents} == {1, 2}
    assert len([p for p in parents if p["page"] == 1]) > 1  # a long page gives several parents
    for p in parents:
        assert len(p["text"]) <= chunking.PARENT_SIZE
        assert all(len(c) <= chunking.CHILD_SIZE and c in p["text"] for c in p["children"])


def test_min_max_scales_to_0_1():
    assert family_docs.min_max([2.0, 4.0, 6.0]).tolist() == [0.0, 0.5, 1.0]
    assert family_docs.min_max([3.0, 3.0]).tolist() == [0.0, 0.0]


CHILDREN = [
    {"id": 1, "parent_id": 10, "text": "Room rent limit is 1% of sum insured per day", "dense": 0.80},
    {"id": 2, "parent_id": 10, "text": "ICU charges are limited to 2% of sum insured", "dense": 0.70},
    {"id": 3, "parent_id": 20, "text": "Ambulance cover up to Rs 2000 per hospitalisation", "dense": 0.30},
    {"id": 4, "parent_id": 30, "text": "Co-payment of 20% for persons above 60 years", "dense": 0.20},
]


def test_hybrid_score_weights_dense_and_keyword():
    scores = family_docs.hybrid_scores("room rent limit", CHILDREN)
    assert max(scores, key=scores.get) == 1  # best on both: 0.6 * 1 + 0.4 * 1
    assert abs(scores[1] - 1.0) < 1e-9
    assert scores[4] < scores[2]  # no keyword match, lowest dense
    # keyword alone can lift a passage the vectors rank low
    ambulance = family_docs.hybrid_scores("ambulance Rs 2000", CHILDREN)
    assert ambulance[3] > ambulance[2]


def test_children_become_parents_with_their_best_score():
    ranked = family_docs.best_parents(CHILDREN, {1: 0.9, 2: 0.5, 3: 0.4})
    assert ranked == [(10, 0.9), (20, 0.4)]


class FakeConn:
    async def fetch(self, sql, *args):
        if "family_doc_children" in sql:
            assert args[0] == SESSION  # only this conversation's chunks
            return CHILDREN
        return [{"id": pid, "file_name": "schedule.pdf", "page": pid // 10, "text": f"parent {pid}"} for pid in args[0]]

    async def close(self):
        pass


def _fake_search(monkeypatch, rank):
    async def fake_connect():
        return FakeConn()

    async def fake_embed(texts, task_type):
        assert task_type == "RETRIEVAL_QUERY"
        return [[0.0] * family_docs.DIMENSIONS]

    monkeypatch.setattr(family_docs, "_connect", fake_connect)
    monkeypatch.setattr(family_docs, "embed_texts", fake_embed)
    monkeypatch.setattr(family_docs, "_rank", rank)


def test_search_reranks_and_drops_what_does_not_answer(monkeypatch):
    _fake_search(monkeypatch, lambda q, records: {"10": 0.95, "20": 0.05, "30": 0.6})
    found = asyncio.run(family_docs.search_document(SESSION, "room rent limit"))
    assert [(p["page"], p["rerank"]) for p in found] == [(1, 0.95), (3, 0.6)]  # 0.05 < threshold


def test_search_keeps_the_hybrid_order_if_the_reranker_fails(monkeypatch):
    def broken(question, records):
        raise RuntimeError("ranking API down")

    _fake_search(monkeypatch, broken)
    found = asyncio.run(family_docs.search_document(SESSION, "room rent limit"))
    assert found[0]["page"] == 1 and found[0]["rerank"] is None and len(found) == family_docs.FINAL_K


def test_no_passages_means_not_found_without_a_model_call():
    assert asyncio.run(family_docs.answer_from_document("room rent?", "Hindi", [])) == family_docs.NOT_FOUND


def _tool_context(state):
    return SimpleNamespace(state=state, session=SimpleNamespace(id=SESSION))


def test_tool_asks_for_a_document_first():
    result = asyncio.run(my_document.ask_my_document("room rent?", "Hindi", _tool_context({})))
    assert result["found"] is False and "paperclip" in result["answer"]


def test_tool_answers_with_pages_or_says_the_document_does_not_say(monkeypatch):
    async def fake_search(session_id, question):
        return [{"file_name": "schedule.pdf", "page": 3, "text": "Room rent 1% of SI", "hybrid": 1.0, "rerank": 0.9}]

    answers = iter(["रूम रेंट सम इंश्योर्ड का 1% है (page 3)", family_docs.NOT_FOUND])

    async def fake_answer(question, language, passages):
        return next(answers)

    monkeypatch.setattr(family_docs, "search_document", fake_search)
    monkeypatch.setattr(family_docs, "answer_from_document", fake_answer)
    ctx = _tool_context({my_document.DOCS_STATE: ["schedule.pdf"]})
    first = asyncio.run(my_document.ask_my_document("room rent?", "Hindi", ctx))
    assert first["found"] and first["pages"] == [{"file_name": "schedule.pdf", "page": 3}]
    second = asyncio.run(my_document.ask_my_document("dental?", "Hindi", ctx))
    assert second["found"] is False


def test_a_pdf_in_the_chat_is_sent_for_reading(monkeypatch):
    sent = {}

    async def fake_read(session_id, data, file_name):
        sent.update(session_id=session_id, data=data, file_name=file_name)
        return {"status": "success", "file_name": "schedule.pdf", "pages": 4, "parents": 9, "children": 41}

    monkeypatch.setattr(callbacks, "read_family_pdf", fake_read)
    pdf = types.Part(inline_data=types.Blob(data=b"%PDF-1.7 ...", mime_type="application/pdf", display_name="schedule.pdf"))
    ctx = SimpleNamespace(user_content=types.Content(role="user", parts=[pdf]), state={}, session=SimpleNamespace(id=SESSION))
    reply = asyncio.run(callbacks.handle_chat_upload(ctx))
    assert sent == {"session_id": SESSION, "data": b"%PDF-1.7 ...", "file_name": "schedule.pdf"}
    assert "schedule.pdf" in reply.parts[0].text and "4 pages" in reply.parts[0].text
    assert ctx.state[my_document.DOCS_STATE] == ["schedule.pdf"]


def test_ingest_refuses_bad_input_before_parsing():
    client = TestClient(ingest_app)

    def post(**body):
        return client.post("/ingest", json={"session_id": SESSION, "file_name": "a.pdf", "pdf_base64": "", **body}).json()

    assert "conversation" in post(session_id="all; DROP TABLE x")["error_message"]
    assert "base64" in post(pdf_base64="not base64!")["error_message"]
    assert "Only PDF" in post(pdf_base64=base64.b64encode(b"MZ executable").decode())["error_message"]
