"""Cloud SQL for PostgreSQL: where claims are saved.

The app connects with the Cloud SQL Python Connector, not to an IP address:
the connector asks the Cloud SQL Admin API for a short-lived certificate,
using the caller's Google credentials (your gcloud login locally, the
service account on Cloud Run, which needs roles/cloudsql.client), and opens
an encrypted connection. So the instance needs no authorised networks.

The database user is `bima_app`; its password is read from Secret Manager
(get_secret), never from code, files or environment variables.

The `claims` table is created on the first connection if it does not exist.
Every claim has an idempotency key: if the voice model calls the tool twice
for the same claim (it can retry), the second call returns the first claim's
number instead of raising a duplicate.

Check the connection and see the latest claims (creates the table if needed):
    python scripts/show_claims.py
"""

import asyncio
import datetime as dt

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
)
"""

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


async def close() -> None:
    """Closes the connectors (for scripts; the server keeps them open)."""
    for connector in _connectors.values():
        await connector.close_async()
    _connectors.clear()
    _schema_ready.clear()
