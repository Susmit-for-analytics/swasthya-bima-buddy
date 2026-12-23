"""Answer cache for the Policy Expert: a policy question is searched once.

The Policy Expert takes 11 to 28 seconds (Agent Search + Gemini 4 Hydrogen),
and the family waits in silence. Many families ask the same few questions
("room rent limit?", "co-pay?") about the same few plans, and the answer
comes from the same policy wording every time. So the first answer is saved
in Cloud SQL, and the next caller who asks the same thing, in other words,
gets it in about a second.

How a question is matched:
  1. The request must say the reply language ("Reply in Hindi. ...") and
     name exactly one of the plans in the data store (PLANS). Otherwise the
     cache is not used and the Policy Expert answers as usual.
  2. The question alone (after "<insurer plan>:") is turned into a vector
     (gemini-embedding-2, 768 numbers) and compared with saved questions of
     the SAME plan, the SAME reply language and the SAME wording version,
     saved in the last 30 days. The plan is left out of the vector: it is
     already an exact filter, and the voice agent and the desk write it
     differently ("Care Health Insurance Ltd, Care Supreme" vs "Care Health
     Insurance Care Supreme"); with it in, unrelated questions scored as
     high as the same question asked again.
  3. Cosine similarity >= 0.90 is a hit. Measured on 22 Dec against "room
     rent limit?": the same question in other English words 0.919 to 0.963;
     the closest different question ("room rent limit and co-pay?") 0.812;
     ICU limit 0.745; co-pay, cataract, cosmetic surgery 0.63 to 0.67. So the
     voice agent and the desk write the question in short English (only the
     answer is in the caller's language), and a Hinglish rewording is simply
     a miss: a miss costs a search, a wrong hit would give a wrong answer.

An answer is shared between the voice app and the desk when the plan and
the reply language match: a Hindi answer is never read to a Bengali caller,
and the desk asks in English unless staff ask for Hindi or Bengali.

The cache never holds a question up for more than CACHE_WAIT_SECONDS (5 s).
The first lookup in a new process takes ~19 s (secret, Cloud SQL
certificate, first embedding); then the search starts at once and the lookup
finishes in the background, which warms the connection for the next caller.

What is saved: only a finished answer with a "Source:" line (the clause),
including "Coverage: not covered" answers. "The policy wording I have does
not say this." is never saved, so the next caller gets a fresh search.

The vectors live in the claims database (pgvector extension, table
answer_cache, created here on first use). With a few thousand rows an exact
search over one plan and language is fast enough, so there is no vector index.

Everything fails open: if the embedding or the database fails, the Policy
Expert answers as if there were no cache. One JSON line per lookup goes to
the log ({"answer_cache": "hit" | "miss" | "stored" | "error", ...}), with
plan, language, similarity and milliseconds, never the words.

ANSWER_CACHE=off turns it off; WORDING_VERSION (config.py) must change when
the policy PDFs change. Try it, list or empty it:
    python scripts/answer_cache.py ask "Reply in Hindi. Care Supreme: room rent limit kya hai?"
    python scripts/answer_cache.py list
    python scripts/answer_cache.py clear
"""

import asyncio
import json
import re
import time

from google.adk.agents.callback_context import CallbackContext
from google.adk.models import LlmResponse
from google.genai import types

from . import db
from .config import get_settings
from .models import embedding_client

DIMENSIONS = 768

# The plans in the Agent Search data store, and the words that name each one.
PLANS = {
    "care_supreme": ("care supreme", "care health"),
    "icici_health_advantedge": ("advantedge", "health advantage", "icici"),
    "aditya_birla_activ_health": ("activ health", "active health", "aditya birla"),
    "national_mediclaim": ("national mediclaim", "national insurance"),
    "sbi_retail_health": ("sbi", "retail health"),
}

SCHEMA = f"""
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS answer_cache (
    id               integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    plan             text        NOT NULL,
    language         text        NOT NULL,
    wording_version  text        NOT NULL,
    question         text        NOT NULL,
    embedding        vector({DIMENSIONS}) NOT NULL,
    answer           text        NOT NULL,
    hits             integer     NOT NULL DEFAULT 0,
    created_at       timestamptz NOT NULL DEFAULT now(),
    last_hit_at      timestamptz
);

CREATE INDEX IF NOT EXISTS answer_cache_plan_language
    ON answer_cache (plan, language, wording_version);
"""

_schema_ready: set[asyncio.AbstractEventLoop] = set()

# Each cacheable request's lookup, kept until its answer arrives: on a miss
# the answer is saved with the lookup's vector (no second embedding call).
_lookups: dict[str, asyncio.Task] = {}
_saving: set[asyncio.Task] = set()  # saves running in the background


def language_of(request: str) -> str | None:
    """The reply language the request starts with ("Reply in Hindi."), or None."""
    match = re.match(r"\s*reply in (hindi|bengali|english|hinglish)\b", request, re.IGNORECASE)
    return match.group(1).capitalize() if match else None


def question_of(request: str) -> str:
    """The question alone: no "Reply in <language>." prefix and no "<insurer plan>:"."""
    question = re.sub(r"^\s*reply in \w+\s*[.:,]?\s*", "", request, flags=re.IGNORECASE)
    if ":" in question:
        question = question.split(":", 1)[1]
    return question.strip()


def plan_of(request: str) -> str | None:
    """The one plan the request names (a key of PLANS), or None if none or several."""
    text = request.lower()
    named = {plan for plan, words in PLANS.items() if any(re.search(rf"\b{w}\b", text) for w in words)}
    return named.pop() if len(named) == 1 else None


def _text(content: types.Content | None) -> str:
    if not content or not content.parts:
        return ""
    return "".join(p.text for p in content.parts if p.text and not p.thought).strip()


def _log(kind: str, **fields) -> None:
    print(json.dumps({"answer_cache": kind} | fields, ensure_ascii=False), flush=True)


def _as_vector(values: list[float]) -> str:
    """pgvector's text form, '[0.1,0.2,...]' (passed as text, cast in SQL)."""
    return "[" + ",".join(f"{v:.7g}" for v in values) + "]"


async def embed(text: str) -> list[float]:
    """The question as a 768-number vector (gemini-embedding-2, one text per call)."""
    result = await embedding_client().aio.models.embed_content(
        model=get_settings().embedding_model,
        contents=text,
        config=types.EmbedContentConfig(
            task_type="SEMANTIC_SIMILARITY", output_dimensionality=DIMENSIONS
        ),
    )
    return list(result.embeddings[0].values)


async def _connect():
    """Opens a database connection; creates the answer_cache table once per event loop."""
    conn = await db.connect()
    loop = asyncio.get_running_loop()
    if loop not in _schema_ready:
        await conn.execute(SCHEMA)
        _schema_ready.add(loop)
    return conn


async def lookup(plan: str, language: str, embedding: list[float]) -> tuple[str | None, float]:
    """The closest saved answer for this plan and language.

    Returns:
        (answer, similarity) when similarity >= CACHE_SIMILARITY, otherwise
        (None, best similarity found; 0.0 if nothing is saved yet).
    """
    s = get_settings()
    conn = await _connect()
    try:
        row = await conn.fetchrow(
            """
            SELECT id, answer, 1 - (embedding <=> $1::text::vector) AS similarity
            FROM answer_cache
            WHERE plan = $2 AND language = $3 AND wording_version = $4
              AND created_at > now() - make_interval(days => $5)
            ORDER BY embedding <=> $1::text::vector
            LIMIT 1
            """,
            _as_vector(embedding), plan, language, s.wording_version, s.cache_days,
        )
        if row is None:
            return None, 0.0
        similarity = float(row["similarity"])
        if similarity < s.cache_similarity:
            return None, similarity
        await conn.execute(
            "UPDATE answer_cache SET hits = hits + 1, last_hit_at = now() WHERE id = $1", row["id"]
        )
        return row["answer"], similarity
    finally:
        await conn.close()


async def store(plan: str, language: str, question: str, embedding: list[float], answer: str) -> None:
    """Saves one answer for later callers."""
    conn = await _connect()
    try:
        await conn.execute(
            """
            INSERT INTO answer_cache (plan, language, wording_version, question, embedding, answer)
            VALUES ($1, $2, $3, $4, $5::text::vector, $6)
            """,
            plan, language, get_settings().wording_version, question, _as_vector(embedding), answer,
        )
    finally:
        await conn.close()


async def _find(request: str, plan: str, language: str) -> tuple[str | None, list[float] | None]:
    """Embeds the question and looks it up.

    Returns:
        (saved answer or None, the question's vector; None if the lookup failed).
    """
    start = time.perf_counter()
    try:
        embedding = await embed(question_of(request))
        answer, similarity = await lookup(plan, language, embedding)
    except Exception as exc:  # the cache must never stop an answer
        _log("error", step="lookup", error=type(exc).__name__)
        return None, None
    ms = round((time.perf_counter() - start) * 1000)
    _log("hit" if answer else "miss", plan=plan, language=language, similarity=round(similarity, 3), ms=ms)
    return answer, embedding


async def answer_from_cache(callback_context: CallbackContext) -> types.Content | None:
    """before_agent_callback on the Policy Expert: answers from the cache on a hit.

    Returning Content skips the agent (no search, no model call); returning
    None lets it answer as usual.
    """
    s = get_settings()
    if not s.answer_cache:
        return None
    request = _text(callback_context.user_content)
    language, plan = language_of(request), plan_of(request)
    if not language or not plan:
        return None
    lookup_task = asyncio.ensure_future(_find(request, plan, language))
    if len(_lookups) > 100:  # answers that never came (errors): forget the oldest
        _lookups.pop(next(iter(_lookups)))
    _lookups[request] = lookup_task
    try:
        # shield: if the wait is over, the lookup still finishes in the background.
        answer, _ = await asyncio.wait_for(asyncio.shield(lookup_task), s.cache_wait_seconds)
    except asyncio.TimeoutError:
        _log("too_slow", plan=plan, language=language, waited_s=s.cache_wait_seconds)
        return None
    if answer:
        _lookups.pop(request, None)
        return types.Content(role="model", parts=[types.Part(text=answer)])
    return None


async def _save(request: str, lookup_task: asyncio.Task, answer: str) -> None:
    """Saves a new answer once its lookup has finished (it may still be running)."""
    found, embedding = await lookup_task
    if found is not None or embedding is None:  # it was a hit, or the lookup failed
        return
    plan, language = plan_of(request), language_of(request)
    try:
        await store(plan, language, question_of(request), embedding, answer)
        _log("stored", plan=plan, language=language)
    except Exception as exc:
        _log("error", step="store", error=type(exc).__name__)


async def save_to_cache(callback_context: CallbackContext, llm_response: LlmResponse) -> None:
    """after_model_callback on the Policy Expert: saves a finished, cited answer.

    The save runs in the background, so it never holds up the answer.
    """
    if llm_response.partial:
        return None
    answer = _text(llm_response.content)
    if "Source:" not in answer:
        return None
    request = _text(callback_context.user_content)
    lookup_task = _lookups.pop(request, None)
    if lookup_task is None:  # not a cacheable request (no language or plan)
        return None
    saving = asyncio.ensure_future(_save(request, lookup_task, answer))
    _saving.add(saving)  # keep a reference until it is done
    saving.add_done_callback(_saving.discard)
    return None


async def wait_for_saves() -> None:
    """Waits for background saves (scripts call this before they exit)."""
    if _saving:
        await asyncio.gather(*_saving)


async def saved_answers(limit: int = 20) -> list[dict]:
    """The saved answers, most used first (for scripts/answer_cache.py)."""
    conn = await _connect()
    try:
        rows = await conn.fetch(
            "SELECT id, plan, language, wording_version, question, hits, created_at, last_hit_at "
            "FROM answer_cache ORDER BY hits DESC, id DESC LIMIT $1",
            limit,
        )
        return [dict(r) for r in rows]
    finally:
        await conn.close()


async def clear() -> int:
    """Deletes every saved answer; returns how many there were."""
    conn = await _connect()
    try:
        status = await conn.execute("DELETE FROM answer_cache")
        return int(status.split()[-1])
    finally:
        await conn.close()
