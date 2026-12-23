"""The families' own documents in Cloud SQL: list, ask, purge.

    python scripts/family_docs.py list                         conversations with documents
    python scripts/family_docs.py ask SESSION_ID "question"    hybrid search + answer, with scores
    python scripts/family_docs.py purge --days 30              delete older documents

The documents come from PDFs attached in the chat (doc_ingest/, bima_buddy/family_docs.py).
"""

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bima_buddy import family_docs  # noqa: E402


async def list_documents() -> None:
    """Prints every stored document: conversation, file, pages, parents, when saved."""
    conn = await family_docs._connect()
    try:
        rows = await conn.fetch(
            "SELECT session_id, file_name, count(DISTINCT page) AS pages, count(*) AS parents, "
            "min(created_at) AS saved FROM family_doc_parents GROUP BY session_id, file_name ORDER BY saved DESC"
        )
    finally:
        await conn.close()
    for r in rows:
        print(f"{r['session_id'][:8]}  {r['saved']:%d %b %H:%M}  {r['file_name']}  {r['pages']} pages, {r['parents']} parents")
    print(f"{len(rows)} documents")


async def ask(session_id: str, question: str, language: str) -> None:
    found = await family_docs.search_document(session_id, question)
    for p in found:
        print(f"page {p['page']}  hybrid {p['hybrid']}  rerank {p['rerank']}  {p['text'][:100]!r}")
    print("\n" + await family_docs.answer_from_document(question, language, found))


def main() -> None:
    """Reads the command (list, ask, purge) and runs it."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list")
    a = sub.add_parser("ask")
    a.add_argument("session_id")
    a.add_argument("question")
    a.add_argument("--language", default="English")
    p = sub.add_parser("purge")
    p.add_argument("--days", type=int, default=30)
    args = parser.parse_args()
    if args.command == "list":
        asyncio.run(list_documents())
    elif args.command == "ask":
        asyncio.run(ask(args.session_id, args.question, args.language))
    else:
        print(f"deleted {asyncio.run(family_docs.purge(args.days))} parent chunks (children with them)")


if __name__ == "__main__":
    main()
