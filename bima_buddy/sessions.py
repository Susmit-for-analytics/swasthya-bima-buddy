"""Conversations (ADK sessions) saved in Cloud SQL for PostgreSQL.

Before this, the voice app kept sessions in memory (memory://): a redeploy, a
restart or a second Cloud Run instance lost the conversation. Now every event
is saved as it happens, in the same database as the claims:

    sessions      one row per conversation: its state (card read, pending
                  read-back, hand-off triggers), created / updated time
    events        every event, in order: the caller's words (transcript),
                  Buddy's reply, each tool call and its result, state changes
                  (no audio)
    user_states   `user:` state, kept across one user's conversations
    app_states    `app:` state, shared by all conversations
    adk_internal_metadata   ADK's schema version

ADK's DatabaseSessionService creates and uses these tables; nothing here
writes them by hand. This module only:
  1. connects it through the Cloud SQL Python Connector, like db.py (user
     bima_app, password from Secret Manager, never in a URL), by giving
     SQLAlchemy db.connect as the way to open a connection;
  2. registers the URI scheme "cloudsql://", so main.py can say
     SESSION_DB_URL=cloudsql:// (ADK's service registry);
  3. keeps a call going when a chat upload saves to the same session during
     the call (CloudSqlSessionService below);
  4. saves an attached photo as a short note, not its bytes: the e-card
     reader has already taken the fields into the state, so the family's
     card photo is not kept in the database.

There is no separate checkpoint: the saved events ARE the checkpoint. Loading
a session by its ID gives back the whole conversation and its state.

Each save is about a dozen round trips (lock the session, read the states,
insert the event, commit): ~3.3 s from India to us-central1, a few ms from
Cloud Run next to the database. A save slower than SLOW_SAVE_MS writes one
log line, {"session_db": "slow_save", "ms": ...}, so a slow database shows
up in the logs before a caller notices it. A save that had to reload after
an upload logs {"session_db": "reloaded_after_upload"}.

Look at saved conversations, or delete old ones:
    python scripts/show_sessions.py
"""

import json
import time

from google.adk.cli.service_registry import get_service_registry
from google.adk.errors import StaleSessionError
from google.adk.events import Event
from google.adk.sessions import DatabaseSessionService, Session
from google.adk.sessions.base_session_service import GetSessionConfig
from google.genai import types
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from . import db

SCHEME = "cloudsql"
SLOW_SAVE_MS = 300


class CloudSqlSessionService(DatabaseSessionService):
    """DatabaseSessionService that keeps a voice call going after a chat upload.

    A call loads its session once, when it starts, and saves each event to
    it. If the family attaches the e-card photo in the chat DURING the call,
    the upload saves its own events to the same session, and the database
    then refuses the call's next save (StaleSessionError: "modified in
    storage since it was loaded"), which would end the call. memory:// never
    checked this.

    Here the call reloads the session's state and revision from the database
    (not its events) and saves again. Nothing is lost: the upload's events and
    state are already saved, and the call's event is saved after them.
    """

    async def append_event(self, session: Session, event: Event) -> Event:
        """Saves one event (attachments left out) and logs a save slower than SLOW_SAVE_MS."""
        start = time.perf_counter()
        try:
            return await self._save(session, without_files(event))
        finally:
            ms = round((time.perf_counter() - start) * 1000)
            if ms >= SLOW_SAVE_MS and not event.partial:
                print(json.dumps({"session_db": "slow_save", "ms": ms}), flush=True)

    async def _save(self, session: Session, event: Event) -> Event:
        """Saves the event; if a chat upload changed the session meanwhile, reloads it and saves again."""
        try:
            return await super().append_event(session, event)
        except StaleSessionError:
            latest = await self.get_session(
                app_name=session.app_name,
                user_id=session.user_id,
                session_id=session.id,
                config=GetSessionConfig(num_recent_events=0),
            )
            session.state.update(latest.state)
            session.last_update_time = latest.last_update_time
            session._storage_update_marker = latest._storage_update_marker
            print(json.dumps({"session_db": "reloaded_after_upload"}), flush=True)
            return await super().append_event(session, event)


def without_files(event: Event) -> Event:
    """The event with each attached file (photo, PDF) replaced by a short note.

    The agent has already read the file from the incoming message (the
    upload callback uses the message, not the saved event).
    """
    parts = event.content.parts if event.content else None
    if not parts or not any(p.inline_data for p in parts):
        return event
    kept = event.model_copy(deep=True)
    kept.content.parts = [
        types.Part(text=f"[{p.inline_data.mime_type or 'file'} attached; not kept]") if p.inline_data else p
        for p in kept.content.parts
    ]
    return kept


def make_engine() -> AsyncEngine:
    """SQLAlchemy engine whose connections come from the Cloud SQL Connector."""
    return create_async_engine(
        "postgresql+asyncpg://",
        async_creator=db.connect,
        # Up to 10 connections per instance (5 kept open). Cloud Run runs at
        # most 5 instances, and each claim / hand-off opens one more briefly.
        pool_size=5,
        max_overflow=5,
        pool_pre_ping=True,  # Cloud SQL closes idle connections: test before use
        pool_recycle=1800,
    )


def _session_service(uri: str, **kwargs) -> CloudSqlSessionService:
    return CloudSqlSessionService(db_engine=make_engine())


def register() -> None:
    """Lets session_service_uri="cloudsql://" mean the Cloud SQL sessions above."""
    get_service_registry().register_session_service(SCHEME, _session_service)
