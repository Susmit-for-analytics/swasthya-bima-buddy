"""Checks the saved conversations (bima_buddy/sessions.py) and main.py's session list.

The session service runs on SQLite in memory: the same ADK code as on Cloud
SQL, without a database server. No model calls.

Run:
    pytest tests/test_sessions.py -v
"""

import asyncio

import pytest
from google.adk.cli.service_registry import get_service_registry
from google.adk.errors import StaleSessionError
from google.adk.events import Event, EventActions
from google.adk.sessions import DatabaseSessionService
from google.genai import types
from starlette.testclient import TestClient

from bima_buddy import sessions
from bima_buddy.sessions import CloudSqlSessionService

SQLITE = "sqlite+aiosqlite:///:memory:"


def _event(author: str, text: str, state: dict | None = None) -> Event:
    return Event(
        author=author,
        invocation_id="inv-1",
        content=types.Content(role="user" if author == "user" else "model", parts=[types.Part(text=text)]),
        actions=EventActions(state_delta=state or {}),
    )


async def _upload_during_call(service):
    """A call and a chat upload save to the same session at the same time."""
    created = await service.create_session(app_name="bima_buddy", user_id="user")
    call = await service.get_session(app_name="bima_buddy", user_id="user", session_id=created.id)
    upload = await service.get_session(app_name="bima_buddy", user_id="user", session_id=created.id)
    await service.append_event(upload, _event("user", "e-card photo", {"family_email": "a@b.in"}))
    await service.append_event(call, _event("bima_buddy", "Card mil gaya."))
    saved = await service.get_session(app_name="bima_buddy", user_id="user", session_id=created.id)
    return call, saved


def test_plain_database_service_would_end_the_call():
    # Why CloudSqlSessionService exists: ADK refuses the call's next save.
    with pytest.raises(StaleSessionError):
        asyncio.run(_upload_during_call(DatabaseSessionService(db_url=SQLITE)))


def test_call_goes_on_after_an_upload_during_the_call():
    call, saved = asyncio.run(_upload_during_call(CloudSqlSessionService(db_url=SQLITE)))
    # Both saved, in order: the upload first, then the call's event.
    assert [e.content.parts[0].text for e in saved.events] == ["e-card photo", "Card mil gaya."]
    assert saved.state["family_email"] == "a@b.in"
    assert call.state["family_email"] == "a@b.in"  # the call now sees the upload's state too


def test_a_conversation_survives_a_new_service(tmp_path):
    # A redeploy or another instance = a new service object on the same database.
    url = f"sqlite+aiosqlite:///{tmp_path / 'sessions.db'}"

    async def run():
        first = CloudSqlSessionService(db_url=url)
        s = await first.create_session(app_name="bima_buddy", user_id="user", state={"ecard_failures": 0})
        await first.append_event(s, _event("user", "Room rent kitna milega?"))
        await first.append_event(s, _event("bima_buddy", "Care Supreme mein koi limit nahi hai.", {"user:language": "Hindi"}))
        await first.close()
        second = CloudSqlSessionService(db_url=url)
        again = await second.get_session(app_name="bima_buddy", user_id="user", session_id=s.id)
        later = await second.create_session(app_name="bima_buddy", user_id="user")
        await second.close()
        return again, later

    again, later = asyncio.run(run())
    assert [e.author for e in again.events] == ["user", "bima_buddy"]
    assert again.state["ecard_failures"] == 0
    assert later.state["user:language"] == "Hindi"  # user: state reaches the user's next conversation


def test_an_attached_photo_is_saved_as_a_note_not_bytes():
    photo = types.Part(inline_data=types.Blob(mime_type="image/png", data=b"card photo bytes"))
    upload = Event(author="user", invocation_id="inv-1",
                   content=types.Content(role="user", parts=[types.Part(text="card"), photo]))

    async def run():
        service = CloudSqlSessionService(db_url=SQLITE)
        s = await service.create_session(app_name="bima_buddy", user_id="user")
        await service.append_event(s, upload)
        return await service.get_session(app_name="bima_buddy", user_id="user", session_id=s.id)

    saved = asyncio.run(run())
    parts = saved.events[0].content.parts
    assert [p.text for p in parts] == ["card", "[image/png attached; not kept]"]
    assert all(p.inline_data is None for p in parts)
    assert upload.content.parts[1].inline_data.data == b"card photo bytes"  # the message itself is untouched


def test_cloudsql_scheme_is_registered():
    sessions.register()
    service = get_service_registry().create_session_service("cloudsql://")
    assert isinstance(service, CloudSqlSessionService)


def test_public_app_hides_the_session_list():
    from main import HideSessionList

    async def inner(scope, receive, send):  # stands for the ADK app
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/plain")]})
        await send({"type": "http.response.body", "body": b"from ADK"})

    client = TestClient(HideSessionList(inner))
    assert client.get("/apps/bima_buddy/users/user/sessions").json() == []
    # One session by its ID, and creating a session, still go to ADK.
    assert client.get("/apps/bima_buddy/users/user/sessions/3f2a-uuid").text == "from ADK"
    assert client.post("/apps/bima_buddy/users/user/sessions").text == "from ADK"
