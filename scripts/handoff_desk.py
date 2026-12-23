"""The claims desk's view of hand-offs: list them and move them along.

A stand-in for the desk staff's screen (in the plan, the Gemini Enterprise
app). Most urgent first; a hand-off moves open -> assigned -> called_back ->
closed, and any other move is refused.

Run from the project root:
    python scripts/handoff_desk.py                      open hand-offs
    python scripts/handoff_desk.py --all                also closed ones
    python scripts/handoff_desk.py assign HO-501 "Officer Name"
    python scripts/handoff_desk.py called_back HO-501
    python scripts/handoff_desk.py close HO-501
"""

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # so "bima_buddy" imports

from bima_buddy import db  # noqa: E402
from bima_buddy.tools.claims import IST  # noqa: E402


def _id(ticket: str) -> int:
    return int(ticket.upper().removeprefix("HO-"))


async def show(include_closed: bool) -> None:
    """Prints the hand-off tickets, most urgent first, with the caller's details."""
    handoffs = await db.latest_handoffs(include_closed=include_closed)
    print(f"{len(handoffs)} hand-off(s){'' if include_closed else ' not closed'}, most urgent first:\n")
    for h in handoffs:
        card = h["context"].get("ecard", {})
        print(
            f"{h['ticket']}  [{h['priority'].upper()}]  {h['reason']}  status: {h['status']}"
            + (f" ({h['assigned_to']})" if h["assigned_to"] else "")
        )
        print(f"    {h['created_at'].astimezone(IST):%d %b %Y %H:%M} IST  language: {h['language']}  "
              f"call back: {h['callback_phone'] or 'no number given'}")
        if card:
            print(f"    {card.get('member_name')}  {card.get('insurer')} / {card.get('plan_name')}  "
                  f"policy {card.get('policy_number')}")
        if h["context"].get("claims"):
            print(f"    claims: {', '.join(h['context']['claims'])}")
        print(f"    summary: {h['summary']}\n")


async def main() -> None:
    """Without an action: shows the tickets; with one: moves a ticket (assign, called_back, close)."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", nargs="?", choices=["assign", "called_back", "close"])
    parser.add_argument("ticket", nargs="?")
    parser.add_argument("officer", nargs="?")
    parser.add_argument("--all", action="store_true", help="include closed hand-offs")
    args = parser.parse_args()
    try:
        if args.action is None:
            await show(args.all)
            return
        if not args.ticket:
            parser.error("give the ticket, for example HO-501")
        status = {"assign": "assigned", "called_back": "called_back", "close": "closed"}[args.action]
        result = await db.set_handoff_status(_id(args.ticket), status, assigned_to=args.officer)
        if result["status"] == "success":
            print(f"{result['ticket']}: {result['from']} -> {result['to']}")
        else:
            print("Refused:", result["error_message"])
    finally:
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
