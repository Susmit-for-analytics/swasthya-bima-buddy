"""The family's own PDF: send it for reading, then answer from it on the call.

  read_family_pdf   (chat) the family attached a PDF with the paperclip:
                    send it to bima-doc-ingest (Docling, parent/child chunks,
                    gemini-embedding-2, Cloud SQL) and say what was read
  ask_my_document   (tool, on the call) hybrid search of THIS conversation's
                    documents (pgvector + BM25, weighted, reranked), then
                    Gemini 3.8 Flash answers from the passages with the page

Retrieval and the answer: bima_buddy/family_docs.py. Parsing: doc_ingest/.
The ingest service is private on Cloud Run: an ID token for its URL, as for
the desk (tools/case_status.py). Locally DOC_INGEST_URL can be
http://localhost:8090 (no token).
"""

import asyncio
import base64

import httpx
from google.adk.tools import ToolContext

from .. import family_docs
from ..config import get_settings
from .case_status import _id_token

INGEST_TIMEOUT_SECONDS = 300
DOCS_STATE = "family_docs"   # names of the files read in this conversation


async def read_family_pdf(session_id: str, data: bytes, file_name: str | None) -> dict:
    """Sends one PDF to bima-doc-ingest; returns its answer (pages, chunks) or an error."""
    base = get_settings().doc_ingest_url
    if not base:
        return {"status": "error", "error_message": "Document reading is not set up (DOC_INGEST_URL)."}
    try:
        token = await asyncio.to_thread(_id_token, base)
        async with httpx.AsyncClient(timeout=INGEST_TIMEOUT_SECONDS) as client:
            reply = await client.post(
                f"{base.rstrip('/')}/ingest",
                json={
                    "session_id": session_id,
                    "file_name": file_name or "document.pdf",
                    "pdf_base64": base64.b64encode(data).decode(),
                },
                headers={"Authorization": f"Bearer {token}"} if token else {},
            )
        reply.raise_for_status()
        return reply.json()
    except Exception as exc:
        return {"status": "error", "error_message": f"Could not read the document: {type(exc).__name__}"}


async def ask_my_document(question: str, language: str, tool_context: ToolContext) -> dict:
    """Answers a question from the family's OWN document attached in the chat.

    Use this for anything about the PDF the family attached (their policy
    schedule, a hospital estimate, a TPA or insurer letter), for example
    "what does my schedule say about room rent?". For the insurer's general
    policy wording use policy_expert instead.

    Args:
        question: The caller's question, in short English.
        language: The caller's language: "Hindi", "Bengali", "English" or "Hinglish".

    Returns:
        {"status": "success", "found": True, "answer": str (in the caller's
        language, with the page), "pages": [{file_name, page}]},
        {"status": "success", "found": False, "answer": str} when the document
        does not say, or {"status": "error", "error_message": str}.
    """
    if not tool_context.state.get(DOCS_STATE):
        return {
            "status": "success", "found": False,
            "answer": "No document is attached yet. Attach the PDF with the paperclip in the chat.",
        }
    try:
        passages = await family_docs.search_document(tool_context.session.id, question)
        answer = await family_docs.answer_from_document(question, language, passages)
    except Exception as exc:
        return {"status": "error", "error_message": f"Could not search the document: {type(exc).__name__}"}
    if answer == family_docs.NOT_FOUND:
        return {"status": "success", "found": False, "answer": "Your document does not say this."}
    return {
        "status": "success", "found": True, "answer": answer,
        "pages": [{"file_name": p["file_name"], "page": p["page"]} for p in passages],
    }
