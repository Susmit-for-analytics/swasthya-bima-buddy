"""Sends an email through the Gmail API, from Buddy's own Gmail account.

The sender (a Gmail account made for Buddy) signed in once with
scripts/gmail_authorize.py, which stored its OAuth refresh token, client ID
and client secret as one JSON secret in Secret Manager. Here that secret is
read with get_secret() (never from a file or env var), turned into Google
credentials, and used to call users.messages.send. The only scope is
gmail.send: Buddy can send mail, not read the inbox.

Send a test email (to any address you own):
    python -c "from bima_buddy.gmail import send_email; print(send_email('you@example.com', 'Test', 'Hello'))"
"""

import base64
import json
from email.message import EmailMessage
from email.utils import formataddr
from functools import lru_cache

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import AuthorizedSession
from google.oauth2.credentials import Credentials
from requests import HTTPError

from .config import get_secret, get_settings

SCOPES = ["https://www.googleapis.com/auth/gmail.send"]
SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"


@lru_cache(maxsize=1)
def _token() -> dict:
    """The stored sign-in: refresh_token, client_id, client_secret, sender."""
    return json.loads(get_secret(get_settings().gmail_oauth_secret))


@lru_cache(maxsize=1)
def _session() -> AuthorizedSession:
    """An HTTP session signed in as Buddy's Gmail account (refresh token from Secret Manager)."""
    token = _token()
    credentials = Credentials(
        token=None,
        refresh_token=token["refresh_token"],
        client_id=token["client_id"],
        client_secret=token["client_secret"],
        token_uri="https://oauth2.googleapis.com/token",
        scopes=SCOPES,
    )
    return AuthorizedSession(credentials)


def _reload_token() -> None:
    """Forget the cached token, so the next send reads the latest secret version.

    The token of an app in Testing expires after 7 days and is renewed by
    re-running scripts/gmail_authorize.py; a running Cloud Run instance would
    otherwise keep the old one until it restarts."""
    get_secret.cache_clear()
    _token.cache_clear()
    _session.cache_clear()


def _send(raw: str) -> str:
    response = _session().post(SEND_URL, json={"raw": raw}, timeout=30)
    response.raise_for_status()
    return response.json()["id"]


def send_email(to: str, subject: str, body: str) -> str:
    """Sends a plain-text email from Buddy's Gmail account.

    If Google refuses the stored sign-in (expired or renewed token), the
    secret is read again and the send is tried once more.

    Returns:
        The Gmail message ID. Raises on any other failure (the caller handles it).
    """
    message = EmailMessage()
    message["To"] = to
    message["From"] = formataddr((get_settings().gmail_sender_name, _token()["sender"]))
    message["Subject"] = subject
    message.set_content(body)
    raw = base64.urlsafe_b64encode(message.as_bytes()).decode()
    try:
        return _send(raw)
    except (RefreshError, HTTPError) as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        if isinstance(exc, HTTPError) and status != 401:
            raise
        _reload_token()
        return _send(raw)
