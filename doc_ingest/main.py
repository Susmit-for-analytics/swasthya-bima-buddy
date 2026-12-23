"""bima-doc-ingest: reads a family's PDF into the claims database (private Cloud Run).

The voice app (bima_buddy/callbacks.py) sends the PDF the family attached in
the chat; this service:
  1. parses it with Docling, page by page (parse.py)
  2. cuts each page into parent and child chunks (chunking.py)
  3. embeds the children with gemini-embedding-2 and saves both levels in
     Cloud SQL / pgvector, under the conversation's session ID
     (bima_buddy/family_docs.py)
Searching and answering happen in the voice app, not here.

Docling needs PyTorch and its layout and table models, which is why this is
its own service: the voice app stays small and starts fast.

    POST /ingest  {"session_id": "<uuid>", "file_name": "schedule.pdf", "pdf_base64": "..."}
      -> {"status": "success", "pages": 4, "parents": 9, "children": 41, "seconds": 18.2}
         or {"status": "error", "error_message": "..."}

Run locally (from the project root, with docling installed):
    uvicorn doc_ingest.main:app --port 8090
"""

import asyncio
import base64
import json
import logging
import re
import tempfile
import time
from pathlib import Path

from fastapi import FastAPI
from pydantic import BaseModel

from bima_buddy import family_docs

from .chunking import parents_and_children

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

SESSION_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
MAX_BYTES = 15 * 1024 * 1024   # a policy schedule or a hospital estimate is far smaller
MAX_PAGES = 60

app = FastAPI(title="bima-doc-ingest")
_one_at_a_time = asyncio.Semaphore(1)  # Docling uses all the CPU; queue the rest


class IngestRequest(BaseModel):
    session_id: str
    file_name: str
    pdf_base64: str


def _error(message: str) -> dict:
    return {"status": "error", "error_message": message}


@app.get("/")
def health() -> dict:
    return {"status": "ok"}


@app.post("/ingest")
async def ingest(request: IngestRequest) -> dict:
    """Checks the upload, parses the PDF with Docling, cuts parent and child chunks and stores them."""
    started = time.perf_counter()
    if not SESSION_ID.fullmatch(request.session_id):
        return _error("Not a conversation ID.")
    try:
        pdf = base64.b64decode(request.pdf_base64, validate=True)
    except ValueError:
        return _error("The file is not valid base64.")
    if not pdf.startswith(b"%PDF"):
        return _error("Only PDF files can be read.")
    if len(pdf) > MAX_BYTES:
        return _error("The file is larger than 15 MB.")
    file_name = Path(request.file_name).name[:120] or "document.pdf"

    from .parse import pdf_pages  # Docling: loaded on the first upload, not at import

    async with _one_at_a_time:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "upload.pdf"
            path.write_bytes(pdf)
            try:
                pages = await asyncio.to_thread(pdf_pages, str(path))
            except Exception as exc:
                logger.exception("parse failed")
                return _error(f"Could not read the PDF: {type(exc).__name__}")
    if not pages:
        return _error("No text found in the PDF.")
    if len(pages) > MAX_PAGES:
        return _error(f"The PDF has {len(pages)} pages; at most {MAX_PAGES} can be read.")
    parsed = time.perf_counter()

    parents = parents_and_children(pages)
    try:
        saved = await family_docs.store_document(request.session_id, file_name, parents)
    except Exception as exc:
        logger.exception("store failed")
        return _error(f"Could not save the document: {type(exc).__name__}")
    result = {
        "status": "success", "file_name": file_name, "pages": len(pages), **saved,
        "seconds": round(time.perf_counter() - started, 1),
    }
    logger.info(json.dumps({**result, "parse_seconds": round(parsed - started, 1)}))
    return result
