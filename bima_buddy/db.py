"""Cloud SQL for PostgreSQL: where claims and hand-offs are saved.

The app connects with the Cloud SQL Python Connector, not to an IP address:
the connector asks the Cloud SQL Admin API for a short-lived certificate,
using the caller's Google credentials (your gcloud login locally, the
service account on Cloud Run, which needs roles/cloudsql.client), and opens
an encrypted connection. So the instance needs no authorised networks.

The database user is `bima_app`; its password is read from Secret Manager
(get_secret), never from code, files or environment variables.

The tables are created on the first connection if they do not exist.
Every claim has an idempotency key: if the voice model calls the tool twice
for the same claim (it can retry), the second call returns the first claim's
number instead of raising a duplicate. Hand-offs have one open ticket per
conversation and reason, for the same purpose.

A hand-off moves open -> assigned -> called_back -> closed (or straight to
closed); set_handoff_status() refuses any other move.

Check the connection and see the latest claims (creates the tables if needed):
    python scripts/show_claims.py
The claims desk's view of hand-offs:
    python scripts/handoff_desk.py
"""

import asyncio
import datetime as dt
import json

from google.cloud.sql.connector import Connector

from .config import get_secret, get_settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS claims (
    id               integer GENERATED ALWAYS AS IDENTITY (START WITH 1001) PRIMARY KEY,
    idempotency_key  text        NOT NULL UNIQUE,
    session_id       text        NOT NULL,
    user_id          text        NOT NULL,
    insurer          text,
    plan_name        text,
    policy_number    text        NOT NULL,
    member_name      text,
    hospital         text        NOT NULL,
    admission_date   date        NOT NULL,
    reason           text        NOT NULL,
    caller_said      text        NOT NULL,
    status           text        NOT NULL DEFAULT 'intimated',
    created_at       timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS handoffs (
    id               integer GENERATED ALWAYS AS IDENTITY (START WITH 501) PRIMARY KEY,
    session_id       text        NOT NULL,
    user_id          text        NOT NULL,
    reason           text        NOT NULL,
    priority         text        NOT NULL,
    language         text,
    callback_phone   text,
    summary          text        NOT NULL,
    context          jsonb       NOT NULL DEFAULT '{}',
    status           text        NOT NULL DEFAULT 'open',
    assigned_to      text,
    created_at       timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now()
);

-- At most one open ticket per conversation and reason: asking twice gives the same ticket.
CREATE UNIQUE INDEX IF NOT EXISTS handoffs_one_open_per_reason
    ON handoffs (session_id, reason) WHERE status <> 'closed';
"""

# Where a hand-off may move next. Anything else is refused.
HANDOFF_MOVES = {
    "open": {"assigned", "closed"},
    "assigned": {"called_back", "closed"},
    "called_back": {"closed"},
    "closed": set(),
}

# One connector per event loop (the connector belongs to the loop it was made in).
_connectors: dict[asyncio.AbstractEventLoop, Connector] = {}
_schema_ready: set[asyncio.AbstractEventLoop] = set()


def claim_ref(claim_id: int) -> str:
    """The claim number the family hears, for example CLM-1001."""
    return f"CLM-{claim_id}"


async def connect():
    """Opens a connection to the claims database (asyncpg)."""
    loop = asyncio.get_running_loop()
    connector = _connectors.get(loop)
    if connector is None:
        # "lazy": fetch the certificate when connecting, not in the background
        # (Cloud Run gives no CPU between requests).
        connector = Connector(loop=loop, refresh_strategy="lazy")
        _connectors[loop] = connector

    settings = get_settings()
    password = await asyncio.to_thread(get_secret, settings.db_password_secret)
    conn = await connector.connect_async(
        settings.db_instance,
        "asyncpg",
        user=settings.db_user,
        password=password,
        db=settings.db_name,
    )
    if loop not in _schema_ready:
        await conn.execute(SCHEMA)
        _schema_ready.add(loop)
    return conn


async def insert_claim(claim: dict) -> tuple[str, bool]:
    """Saves a claim intimation.

    Args:
        claim: idempotency_key, session_id, user_id, insurer, plan_name,
            policy_number, member_name, hospital, admission_date (ISO date
            string), reason, caller_said.

    Returns:
        (claim number such as "CLM-1001", True if new / False if this claim
        was already saved).
    """
    conn = await connect()
    try:
        row = await conn.fetchrow(
            """
            INSERT INTO claims (idempotency_key, session_id, user_id, insurer, plan_name,
                                policy_number, member_name, hospital, admission_date,
                                reason, caller_said)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
            ON CONFLICT (idempotency_key) DO NOTHING
            RETURNING id
            """,
            claim["idempotency_key"],
            claim["session_id"],
            claim["user_id"],
            claim.get("insurer"),
            claim.get("plan_name"),
            claim["policy_number"],
            claim.get("member_name"),
            claim["hospital"],
            dt.date.fromisoformat(claim["admission_date"]),
            claim["reason"],
            claim["caller_said"],
        )
        if row is not None:
            return claim_ref(row["id"]), True
        row = await conn.fetchrow(
            "SELECT id FROM claims WHERE idempotency_key = $1", claim["idempotency_key"]
        )
        return claim_ref(row["id"]), False
    finally:
        await conn.close()


async def latest_claims(limit: int = 10) -> list[dict]:
    """The most recent claims, newest first."""
    conn = await connect()
    try:
        rows = await conn.fetch(
            "SELECT id, insurer, plan_name, hospital, admission_date, reason, caller_said, "
            "status, created_at FROM claims ORDER BY id DESC LIMIT $1",
            limit,
        )
        return [dict(r) | {"claim_ref": claim_ref(r["id"])} for r in rows]
    finally:
        await conn.close()


def handoff_ref(handoff_id: int) -> str:
    """The ticket number the family hears, for example HO-501."""
    return f"HO-{handoff_id}"


async def insert_handoff(handoff: dict) -> tuple[str, bool]:
    """Saves a callback request for a human claims officer.

    Args:
        handoff: session_id, user_id, reason, priority, language,
            callback_phone, summary, context (dict).

    Returns:
        (ticket number such as "HO-501", True if new / False if an open
        ticket for this conversation and reason already existed).
    """
    conn = await connect()
    try:
        row = await conn.fetchrow(
            """
            INSERT INTO handoffs (session_id, user_id, reason, priority, language,
                                  callback_phone, summary, context)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8::jsonb)
            ON CONFLICT (session_id, reason) WHERE status <> 'closed' DO NOTHING
            RETURNING id
            """,
            handoff["session_id"],
            handoff["user_id"],
            handoff["reason"],
            handoff["priority"],
            handoff.get("language"),
            handoff.get("callback_phone"),
            handoff["summary"],
            json.dumps(handoff.get("context") or {}, ensure_ascii=False),
        )
        if row is not None:
            return handoff_ref(row["id"]), True
        row = await conn.fetchrow(
            "SELECT id FROM handoffs WHERE session_id = $1 AND reason = $2 AND status <> 'closed'",
            handoff["session_id"],
            handoff["reason"],
        )
        return handoff_ref(row["id"]), False
    finally:
        await conn.close()


async def latest_handoffs(limit: int = 20, include_closed: bool = False) -> list[dict]:
    """Hand-offs for the claims desk: most urgent first, then oldest first."""
    conn = await connect()
    try:
        rows = await conn.fetch(
            """
            SELECT id, reason, priority, language, callback_phone, summary, context,
                   status, assigned_to, created_at, updated_at
            FROM handoffs
            WHERE $1 OR status <> 'closed'
            ORDER BY CASE priority WHEN 'urgent' THEN 0 WHEN 'high' THEN 1 ELSE 2 END, id
            LIMIT $2
            """,
            include_closed,
            limit,
        )
        return [
            dict(r) | {"ticket": handoff_ref(r["id"]), "context": json.loads(r["context"])}
            for r in rows
        ]
    finally:
        await conn.close()


async def set_handoff_status(handoff_id: int, status: str, assigned_to: str | None = None) -> dict:
    """Moves a hand-off along its lifecycle (see HANDOFF_MOVES).

    Returns:
        {"status": "success", "ticket", "from", "to"} or
        {"status": "error", "error_message": str}.
    """
    conn = await connect()
    try:
        async with conn.transaction():
            row = await conn.fetchrow("SELECT status FROM handoffs WHERE id = $1 FOR UPDATE", handoff_id)
            if row is None:
                return {"status": "error", "error_message": f"No hand-off {handoff_ref(handoff_id)}."}
            if status not in HANDOFF_MOVES[row["status"]]:
                return {
                    "status": "error",
                    "error_message": f"{handoff_ref(handoff_id)} is '{row['status']}': it cannot move to '{status}'.",
                }
            await conn.execute(
                "UPDATE handoffs SET status = $2, assigned_to = COALESCE($3, assigned_to), "
                "updated_at = now() WHERE id = $1",
                handoff_id,
                status,
                assigned_to,
            )
        return {"status": "success", "ticket": handoff_ref(handoff_id), "from": row["status"], "to": status}
    finally:
        await conn.close()


async def close() -> None:
    """Closes the connectors (for scripts; the server keeps them open)."""
    for connector in _connectors.values():
        await connector.close_async()
    _connectors.clear()
    _schema_ready.clear()
