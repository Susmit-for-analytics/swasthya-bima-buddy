"""Shows the voice app's saved conversations (Cloud SQL), or deletes old ones.

list           the latest conversations: when, how many events, what the
               state holds, and the claim / hand-off / pre-auth each one led
               to (they share the session ID)
show ID        one conversation, event by event: who spoke, what was said
               (transcript), which tool was called (the start of the ID is enough)
purge --days N delete conversations not touched for N days (default 30),
               with all their events, through ADK's own delete_session

The conversations hold what families said (names, policy numbers, phone
numbers): run this only as the app's developer or claims staff.

Run from the project root:
    python scripts/show_sessions.py list
    python scripts/show_sessions.py show 3f2a
    python scripts/show_sessions.py purge --days 30
"""

import argparse
import asyncio
import datetime as dt
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # so "bima_buddy" imports

from bima_buddy import db  # noqa: E402
from bima_buddy.sessions import CloudSqlSessionService, make_engine  # noqa: E402
from bima_buddy.tools.claims import IST  # noqa: E402

APP = "bima_buddy"


def _ist(t: dt.datetime) -> str:
    if t.tzinfo is None:  # ADK stores UTC
        t = t.replace(tzinfo=dt.timezone.utc)
    return f"{t.astimezone(IST):%d %b %H:%M} IST"


def _what(event: dict) -> str:
    """One line for an event: words spoken or written, or the tool called."""
    bits = []
    for key in ("input_transcription", "output_transcription"):
        text = (event.get(key) or {}).get("text")
        if text:
            bits.append(text.strip())
    for part in (event.get("content") or {}).get("parts") or []:
        if part.get("text") and not part.get("thought"):
            bits.append(part["text"].strip())
        if part.get("function_call"):
            bits.append(f"[calls {part['function_call']['name']}]")
        if part.get("function_response"):
            bits.append(f"[{part['function_response']['name']} answered]")
        if part.get("inline_data"):
            bits.append(f"[{part['inline_data'].get('mime_type', 'file')} attached]")
    state = (event.get("actions") or {}).get("state_delta") or {}
    if state:
        bits.append(f"(state: {', '.join(state)})")
    return " ".join(bits)[:160]


async def show_list(limit: int = 15) -> None:
    """Prints the latest saved conversations with their claims, tickets and drafts."""
    conn = await db.connect()
    try:
        rows = await conn.fetch(
            """
            SELECT s.id, s.create_time, s.update_time, s.state,
                   (SELECT count(*) FROM events e WHERE e.app_name = s.app_name
                      AND e.user_id = s.user_id AND e.session_id = s.id) AS events,
                   (SELECT string_agg('CLM-' || id, ' ') FROM claims WHERE session_id = s.id) AS claims,
                   (SELECT string_agg('HO-' || id, ' ') FROM handoffs WHERE session_id = s.id) AS handoffs,
                   (SELECT string_agg('PA-' || id, ' ') FROM preauth_drafts WHERE session_id = s.id) AS preauths
            FROM sessions s WHERE s.app_name = $1
            ORDER BY s.update_time DESC LIMIT $2
            """,
            APP, limit,
        )
    finally:
        await conn.close()
    print(f"{len(rows)} latest conversation(s):")
    for r in rows:
        state = r["state"] if isinstance(r["state"], dict) else json.loads(r["state"] or "{}")
        links = " ".join(x for x in (r["claims"], r["handoffs"], r["preauths"]) if x) or "-"
        print(
            f"  {r['id'][:8]}  started {_ist(r['create_time'])}, last {_ist(r['update_time'])}  "
            f"{r['events']} events  led to: {links}  state: {', '.join(state) or '-'}"
        )


async def show_one(prefix: str) -> None:
    """Prints one conversation's turns (found by the start of its ID)."""
    conn = await db.connect()
    try:
        ids = await conn.fetch(
            "SELECT id FROM sessions WHERE app_name = $1 AND id LIKE $2 || '%'", APP, prefix
        )
        if len(ids) != 1:
            print(f"{len(ids)} conversations start with '{prefix}': give more of the ID.")
            return
        session_id = ids[0]["id"]
        events = await conn.fetch(
            "SELECT timestamp, event_data FROM events WHERE app_name = $1 AND session_id = $2 "
            "ORDER BY timestamp, id",
            APP, session_id,
        )
    finally:
        await conn.close()
    print(f"Conversation {session_id}, {len(events)} events:")
    for e in events:
        data = e["event_data"] if isinstance(e["event_data"], dict) else json.loads(e["event_data"] or "{}")
        line = _what(data)
        if line:
            print(f"  {_ist(e['timestamp'])}  {data.get('author', '?'):<14} {line}")


async def purge(days: int) -> None:
    """Deletes conversations not used for the given number of days."""
    conn = await db.connect()
    try:
        old = await conn.fetch(
            "SELECT user_id, id FROM sessions WHERE app_name = $1 "
            "AND update_time < now() - make_interval(days => $2)",
            APP, days,
        )
    finally:
        await conn.close()
    service = CloudSqlSessionService(db_engine=make_engine())
    for row in old:
        await service.delete_session(app_name=APP, user_id=row["user_id"], session_id=row["id"])
    await service.db_engine.dispose()
    print(f"Deleted {len(old)} conversation(s) not touched for {days} days.")


async def main() -> None:
    """Reads the command (list, show, purge) and runs it."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list")
    sub.add_parser("show").add_argument("session_id")
    sub.add_parser("purge").add_argument("--days", type=int, default=30)
    args = parser.parse_args()
    try:
        if args.command == "list":
            await show_list()
        elif args.command == "show":
            await show_one(args.session_id)
        else:
            await purge(args.days)
    finally:
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
