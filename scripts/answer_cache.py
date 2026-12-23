"""Try, list or empty the Policy Expert's answer cache (bima_buddy/answer_cache.py).

ask    runs the Policy Expert on one or more requests, one after another in
       one process (like a running server), exactly as the voice agent and
       the Claims Desk call it, and prints each answer, where it came from
       (cache or search) and how long it took. The first lookup in a new
       process is slow (cold start), so the first request is searched; ask
       the same thing again in other words to see a cache hit.
list   shows the saved answers, most used first.
clear  deletes every saved answer.

Run from the project root:
    python scripts/answer_cache.py ask "Reply in Hindi. Care Supreme: room rent limit?" "Reply in Hindi. Care Supreme: is there any limit on room rent?"
    python scripts/answer_cache.py list
    python scripts/answer_cache.py clear
"""

import argparse
import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # so "bima_buddy" imports

from google.adk.runners import InMemoryRunner  # noqa: E402
from google.genai import types  # noqa: E402

from bima_buddy import answer_cache, db  # noqa: E402
from bima_buddy.policy_expert import policy_expert  # noqa: E402
from bima_buddy.tools.claims import IST  # noqa: E402


async def ask(request: str) -> None:
    """Asks the Policy Expert one question and prints the answer, the time and whether it searched or hit the cache."""
    runner = InMemoryRunner(agent=policy_expert, app_name="answer_cache_check")
    session = await runner.session_service.create_session(app_name="answer_cache_check", user_id="script")
    message = types.Content(role="user", parts=[types.Part(text=request)])
    start = time.perf_counter()
    answer, searched = "", False
    async for event in runner.run_async(user_id="script", session_id=session.id, new_message=message):
        if event.grounding_metadata:
            searched = True
        if event.content and event.content.parts:
            answer = "".join(p.text for p in event.content.parts if p.text and not p.thought)
    seconds = time.perf_counter() - start
    print(f"\n{answer}\n")
    print(f"From: {'search (Agent Search + Hydrogen)' if searched else 'cache'}   time: {seconds:.1f} s")


async def show() -> None:
    """Prints the saved answers: plan, language, hits, when saved and last used."""
    rows = await answer_cache.saved_answers()
    print(f"{len(rows)} saved answer(s):")
    for r in rows:
        last = f"last hit {r['last_hit_at'].astimezone(IST):%d %b %H:%M}" if r["last_hit_at"] else "never hit"
        print(
            f"  #{r['id']}  {r['plan']}  {r['language']}  hits {r['hits']}  "
            f"saved {r['created_at'].astimezone(IST):%d %b %H:%M} IST, {last}  '{r['question']}'"
        )


async def main() -> None:
    """Reads the command (ask, list, clear) and runs it."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("ask").add_argument("requests", nargs="+")
    sub.add_parser("list")
    sub.add_parser("clear")
    args = parser.parse_args()
    try:
        if args.command == "ask":
            for request in args.requests:
                print(f"\n>>> {request}")
                await ask(request)
                await answer_cache.wait_for_saves()  # a server saves in the background
        elif args.command == "list":
            await show()
        else:
            print(f"Deleted {await answer_cache.clear()} saved answer(s).")
    finally:
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
