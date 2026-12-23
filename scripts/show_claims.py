"""Shows the latest claims in Cloud SQL (and checks the connection).

Connects the same way the app does (Cloud SQL Python Connector, user
bima_app, password from Secret Manager), creates the claims table if it is
missing, and prints the newest claims with times in India time.

Run from the project root:
    python scripts/show_claims.py
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # so "bima_buddy" imports

from bima_buddy import db  # noqa: E402
from bima_buddy.config import get_settings  # noqa: E402
from bima_buddy.tools.claims import IST  # noqa: E402


async def main() -> None:
    """Checks the Cloud SQL connection and prints the latest claims."""
    settings = get_settings()
    print(f"Connecting to {settings.db_instance}, database {settings.db_name}, user {settings.db_user} ...")
    try:
        claims = await db.latest_claims()
    finally:
        await db.close()
    print(f"Table 'claims' is ready. {len(claims)} recent claim(s):")
    for c in claims:
        print(
            f"  {c['claim_ref']}  {c['created_at'].astimezone(IST):%d %b %Y %H:%M} IST  "
            f"{c['insurer']} / {c['plan_name']}  {c['hospital']}  admitted {c['admission_date']}  "
            f"'{c['reason']}'  caller said: '{c['caller_said']}'  [{c['status']}]"
        )


if __name__ == "__main__":
    asyncio.run(main())
