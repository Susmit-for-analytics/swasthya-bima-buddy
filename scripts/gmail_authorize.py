"""One-time sign-in of Buddy's Gmail account; stores the token in Secret Manager.

Before running (Google Cloud console, project of the app):
  1. Google Auth Platform > Branding: app name "Swasthya-Bima Buddy",
     developer contact = the sender Gmail. Audience: External, Testing, and
     the sender Gmail added as a test user. In Testing the token expires
     after 7 days: run this script again to renew it (no deploy needed).
  2. Data access: add the scope .../auth/gmail.send.
  3. Clients > Create client > Desktop app. Download the JSON.

Then run from the project root, and sign in in the browser AS THE SENDER
account (Google warns the app is unverified: Advanced > Go to ...):
    python scripts/gmail_authorize.py client_secret_XXXX.json --sender bimabuddy091@gmail.com
    python scripts/gmail_authorize.py ... --test-to you@example.com    also send a test email

It writes {refresh_token, client_id, client_secret, sender} as a new version
of the secret bima-buddy-gmail-oauth (created if missing). Delete the
downloaded client JSON afterwards: nothing is kept on disk.
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from google.api_core.exceptions import AlreadyExists  # noqa: E402
from google.cloud import secretmanager  # noqa: E402
from google_auth_oauthlib.flow import InstalledAppFlow  # noqa: E402

from bima_buddy.config import get_settings  # noqa: E402
from bima_buddy.gmail import SCOPES  # noqa: E402


def store(project: str, secret_id: str, value: str) -> str:
    """Saves the value as a new version of the secret (creates the secret first if needed)."""
    client = secretmanager.SecretManagerServiceClient()
    parent = f"projects/{project}"
    try:
        client.create_secret(parent=parent, secret_id=secret_id,
                             secret={"replication": {"automatic": {}}})
    except AlreadyExists:
        pass
    version = client.add_secret_version(parent=f"{parent}/secrets/{secret_id}",
                                        payload={"data": value.encode()})
    return version.name


def main() -> None:
    """Signs in Buddy's Gmail account in the browser and stores the token in Secret Manager."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("client_json", type=Path, help="the Desktop OAuth client JSON from the console")
    parser.add_argument("--sender", required=True, help="the Gmail address you sign in with")
    parser.add_argument("--test-to", help="send a test email to this address afterwards")
    args = parser.parse_args()

    flow = InstalledAppFlow.from_client_secrets_file(str(args.client_json), scopes=SCOPES)
    credentials = flow.run_local_server(port=0, access_type="offline", prompt="consent")
    if not credentials.refresh_token:
        sys.exit("No refresh token came back; run again (the consent screen must be shown).")

    settings = get_settings()
    token = {"refresh_token": credentials.refresh_token, "client_id": credentials.client_id,
             "client_secret": credentials.client_secret, "sender": args.sender}
    name = store(settings.project, settings.gmail_oauth_secret, json.dumps(token))
    print(f"stored {name}")

    if args.test_to:
        from bima_buddy.gmail import send_email

        message_id = send_email(args.test_to, "Swasthya-Bima Buddy: test email",
                                "This is a test from Swasthya-Bima Buddy. Gmail sending works.")
        print(f"test email sent to {args.test_to}: message {message_id}")


if __name__ == "__main__":
    main()
