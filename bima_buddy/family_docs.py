"""The family's own documents: store, search and answer (RAG on Cloud SQL + pgvector).

The family attaches a PDF in the chat (their policy schedule, a hospital
estimate, a TPA letter). The private service bima-doc-ingest (doc_ingest/)
parses it with Docling and cuts it into parent and child chunks; this module
stores them and answers questions from them during the call.

Storage (the claims database, next to the answer cache):
  family_doc_parents   one row per parent chunk: session, file, page, text
                       (what the answer model reads)
  family_doc_children  small child chunks of a parent with their
                       gemini-embedding-2 vector (what the search matches)
Every row carries the conversation's session ID, and every search is limited
to it: a family only ever searches its own documents. Rows older than 30 days
are deleted (scripts/family_docs.py purge), like the conversations.

Search (search_document), as in the hybrid retriever of the course notebooks:
  1. dense:   pgvector cosine similarity of the question to each child
  2. keyword: BM25 (rank_bm25) over the same children
  3. each list min-max normalised to 0-1, then
     hybrid = DENSE_WEIGHT * dense + (1 - DENSE_WEIGHT) * keyword
  4. children -> their parents (a parent keeps its best child's score)
  5. rerank the best parents with Google's Ranking API (a hosted
     cross-encoder, semantic-ranker-default) and drop those below
     RERANK_THRESHOLD; if the Ranking API fails, the hybrid order is kept
  6. the top FINAL_K parents, or nothing ("not in your document")
Then answer_from_document() asks Gemini 3.8 Flash to answer from those
parents only, citing the page, in the caller's language.

Try it: python scripts/family_docs.py ask SESSION_ID "What is the room rent limit?"
"""

import asyncio
import json
import re
import time

import google.auth
import google.auth.transport.requests
import httpx
from google.genai import types

from . import db
from .config import get_settings
from .models import embedding_client



def _log(kind: str, **fields) -> None:
    """One JSON line on stdout: Cloud Run turns it into jsonPayload.family_docs (like answer_cache)."""
    print(json.dumps({"family_docs": kind} | fields, ensure_ascii=False), flush=True)

DIMENSIONS = 768
EMBED_BATCH = 50          # child texts per embedding call (one vector per Content)
DENSE_K = 20              # children taken from the vector search
KEYWORD_K = 20            # children taken from BM25
DENSE_WEIGHT = 0.6        # hybrid = 0.6 dense + 0.4 keyword (course notebook)
RERANK_TOP_N = 8          # parents sent to the reranker
RERANK_THRESHOLD = 0.2    # below this the passage does not answer the question
FINAL_K = 3               # parents given to the answer model
RANKING_MODEL = "semantic-ranker-default@latest"
NOT_FOUND = "NOT_FOUND"

SCHEMA = """
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS family_doc_parents (
    id          integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    session_id  text        NOT NULL,
    file_name   text        NOT NULL,
    page        integer     NOT NULL,
    text        text        NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS family_doc_parents_session ON family_doc_parents (session_id);

CREATE TABLE IF NOT EXISTS family_doc_children (
    id          integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    parent_id   integer     NOT NULL REFERENCES family_doc_parents (id) ON DELETE CASCADE,
    session_id  text        NOT NULL,
    text        text        NOT NULL,
    embedding   vector(768) NOT NULL
);
CREATE INDEX IF NOT EXISTS family_doc_children_session ON family_doc_children (session_id);
"""

ANSWER_PROMPT = """You answer a family's question from THEIR OWN insurance document.
Use only the passages below. Reply in {language}, in 1 to 3 short sentences, and
say which page it is on, for example "(page 3)". Keep names, amounts, policy
terms and clause numbers as written. If the passages do not answer the
question, reply exactly {not_found}.

Question: {question}

Passages:
{passages}
"""

_schema_ready: set[asyncio.AbstractEventLoop] = set()


async def _connect():
    conn = await db.connect()
    loop = asyncio.get_running_loop()
    if loop not in _schema_ready:
        await conn.execute(SCHEMA)
        _schema_ready.add(loop)
    return conn


def _as_vector(values: list[float]) -> str:
    return "[" + ",".join(f"{v:.6f}" for v in values) + "]"


async def embed_texts(texts: list[str], task_type: str) -> list[list[float]]:
    """gemini-embedding-2 vectors, one per text (each text is its own Content)."""
    vectors: list[list[float]] = []
    for start in range(0, len(texts), EMBED_BATCH):
        batch = texts[start : start + EMBED_BATCH]
        result = await embedding_client().aio.models.embed_content(
            model=get_settings().embedding_model,
            contents=[types.Content(parts=[types.Part(text=t)]) for t in batch],
            config=types.EmbedContentConfig(task_type=task_type, output_dimensionality=DIMENSIONS),
        )
        vectors.extend(e.values for e in result.embeddings)
    return vectors


async def store_document(session_id: str, file_name: str, parents: list[dict]) -> dict:
    """Saves one parsed document: parents [{page, text, children: [text]}].

    Uploading the same file name again in a conversation replaces it.
    """
    children = [(i, child) for i, p in enumerate(parents) for child in p["children"]]
    vectors = await embed_texts([text for _, text in children], "RETRIEVAL_DOCUMENT")
    conn = await _connect()
    try:
        async with conn.transaction():
            await conn.execute(
                "DELETE FROM family_doc_parents WHERE session_id = $1 AND file_name = $2", session_id, file_name
            )
            parent_ids = [
                await conn.fetchval(
                    "INSERT INTO family_doc_parents (session_id, file_name, page, text) VALUES ($1, $2, $3, $4) RETURNING id",
                    session_id, file_name, p["page"], p["text"],
                )
                for p in parents
            ]
            await conn.executemany(
                "INSERT INTO family_doc_children (parent_id, session_id, text, embedding) VALUES ($1, $2, $3, $4::vector)",
                [(parent_ids[i], session_id, text, _as_vector(v)) for (i, text), v in zip(children, vectors)],
            )
    finally:
        await conn.close()
    return {"parents": len(parents), "children": len(children)}


def min_max(values) -> list[float]:
    """Scales scores to 0-1 (all equal -> all 0), as in the course notebook."""
    values = [float(v) for v in values]
    if not values or max(values) == min(values):
        return [0.0] * len(values)
    low, high = min(values), max(values)
    return [(v - low) / (high - low) for v in values]


def tokens(text: str) -> list[str]:
    return re.findall(r"\w+", text.lower())


def hybrid_scores(question: str, children: list[dict]) -> dict[int, float]:
    """child id -> DENSE_WEIGHT * dense + (1 - DENSE_WEIGHT) * keyword, both min-max scaled.

    children: [{id, text, dense}] with `dense` the cosine similarity to the question.
    Only each retriever's top DENSE_K / KEYWORD_K count; a child outside a list gets 0 there.
    """
    if not children:
        return {}
    # Imported here: the Claims Desk imports bima_buddy but never searches documents,
    # and its container does not install rank-bm25.
    from rank_bm25 import BM25Okapi

    dense_top = sorted(children, key=lambda c: c["dense"], reverse=True)[:DENSE_K]
    dense = dict(zip((c["id"] for c in dense_top), min_max([c["dense"] for c in dense_top])))

    bm25 = BM25Okapi([tokens(c["text"]) or [""] for c in children]).get_scores(tokens(question))
    keyword_top = sorted(zip((c["id"] for c in children), bm25), key=lambda x: x[1], reverse=True)[:KEYWORD_K]
    keyword = dict(zip((cid for cid, _ in keyword_top), min_max([s for _, s in keyword_top])))

    return {
        cid: DENSE_WEIGHT * dense.get(cid, 0.0) + (1 - DENSE_WEIGHT) * keyword.get(cid, 0.0)
        for cid in set(dense) | set(keyword)
    }


def best_parents(children: list[dict], scores: dict[int, float]) -> list[tuple[int, float]]:
    """Children -> their parents; a parent keeps the best score of its children."""
    by_parent: dict[int, float] = {}
    for c in children:
        if c["id"] in scores:
            by_parent[c["parent_id"]] = max(by_parent.get(c["parent_id"], 0.0), scores[c["id"]])
    return sorted(by_parent.items(), key=lambda x: x[1], reverse=True)


def _rank(question: str, records: list[dict]) -> dict[str, float]:
    """Google's Ranking API (hosted cross-encoder): record id -> relevance 0-1."""
    credentials, project = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    credentials.refresh(google.auth.transport.requests.Request())
    project = get_settings().project or project
    reply = httpx.post(
        f"https://discoveryengine.googleapis.com/v1/projects/{project}/locations/global/"
        "rankingConfigs/default_ranking_config:rank",
        json={"model": RANKING_MODEL, "query": question, "records": records, "topN": len(records)},
        headers={"Authorization": f"Bearer {credentials.token}", "x-goog-user-project": project},
        timeout=15,
    )
    reply.raise_for_status()
    return {r["id"]: float(r.get("score", 0.0)) for r in reply.json().get("records", [])}


async def search_document(session_id: str, question: str) -> list[dict]:
    """The best parent passages of this conversation's documents for a question.

    Returns:
        [{file_name, page, text, hybrid, rerank}] best first, at most FINAL_K;
        [] when nothing is relevant.
    """
    started = time.perf_counter()
    [query_vector] = await embed_texts([question], "RETRIEVAL_QUERY")
    conn = await _connect()
    try:
        rows = await conn.fetch(
            "SELECT id, parent_id, text, 1 - (embedding <=> $2::vector) AS dense "
            "FROM family_doc_children WHERE session_id = $1",
            session_id, _as_vector(query_vector),
        )
        children = [dict(r) for r in rows]
        ranked = best_parents(children, hybrid_scores(question, children))[:RERANK_TOP_N]
        parents = {
            r["id"]: dict(r)
            for r in await conn.fetch(
                "SELECT id, file_name, page, text FROM family_doc_parents WHERE id = ANY($1::int[])",
                [pid for pid, _ in ranked],
            )
        }
    finally:
        await conn.close()
    if not ranked:
        return []

    candidates = [{**parents[pid], "hybrid": round(float(score), 3), "rerank": None} for pid, score in ranked]
    try:
        rerank = await asyncio.to_thread(
            _rank, question, [{"id": str(c["id"]), "content": c["text"][:4000]} for c in candidates]
        )
        for c in candidates:
            c["rerank"] = round(rerank.get(str(c["id"]), 0.0), 3)
        candidates = sorted(
            (c for c in candidates if c["rerank"] >= RERANK_THRESHOLD), key=lambda c: c["rerank"], reverse=True
        )
    except Exception as exc:  # fail open: keep the hybrid order
        _log("rerank_failed", error=type(exc).__name__)
    found = candidates[:FINAL_K]
    _log(
        "search", children=len(children), found=len(found),
        top_rerank=found[0].get("rerank") if found else None,
        pages=[c["page"] for c in found], ms=round((time.perf_counter() - started) * 1000),
    )
    return [{k: c[k] for k in ("file_name", "page", "text", "hybrid", "rerank")} for c in found]


async def answer_from_document(question: str, language: str, passages: list[dict]) -> str:
    """Gemini 3.8 Flash answers from the passages only; NOT_FOUND if they don't say."""
    if not passages:
        return NOT_FOUND
    text = "\n\n".join(f"[{p['file_name']}, page {p['page']}]\n{p['text']}" for p in passages)
    started = time.perf_counter()
    reply = await embedding_client().aio.models.generate_content(
        model=get_settings().vision_model,
        contents=ANSWER_PROMPT.format(language=language, not_found=NOT_FOUND, question=question, passages=text),
        config=types.GenerateContentConfig(
            temperature=0, thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.LOW)
        ),
    )
    answer = (reply.text or NOT_FOUND).strip()
    _log("answer", found=answer != NOT_FOUND, ms=round((time.perf_counter() - started) * 1000))
    return answer


async def documents_of(session_id: str) -> list[dict]:
    """The files saved for a conversation: [{file_name, pages, chunks}]."""
    conn = await _connect()
    try:
        rows = await conn.fetch(
            "SELECT file_name, count(DISTINCT page) AS pages, count(*) AS chunks FROM family_doc_parents "
            "WHERE session_id = $1 GROUP BY file_name ORDER BY file_name",
            session_id,
        )
    finally:
        await conn.close()
    return [dict(r) for r in rows]


async def purge(days: int) -> int:
    """Deletes documents older than `days` days (children go with their parents)."""
    conn = await _connect()
    try:
        status = await conn.execute(
            "DELETE FROM family_doc_parents WHERE created_at < now() - make_interval(days => $1)", days
        )
    finally:
        await conn.close()
    return int(status.split()[-1])
