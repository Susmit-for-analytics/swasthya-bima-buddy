"""Deploys the Claims Desk agent to Agent Runtime with agents-cli.

Agent Runtime builds a container from desk_runtime/Dockerfile. The desk agent
(claims_desk/) and the package it shares with the voice agent (bima_buddy/)
live at the repo root, so this script first copies them into desk_runtime/
(the copies are git-ignored), then runs `agents-cli deploy` there.

It runs as the same service account as the Cloud Run voice agent
(bima-buddy-sa), which already has every role the desk needs: Gemini,
Secret Manager, Cloud SQL, Agent Search, logs and traces.

Every deploy updates the same Agent Runtime agent, the one named
bima-claims-desk: the script looks it up and writes its ID into
desk_runtime/deployment_metadata.json, so a fresh checkout (GitHub Actions)
updates it too, and the Gemini Enterprise registration keeps working.

Agent Runtime refuses an update while another one is still running
("Cannot update ReasoningEngine ... not in ACTIVE state. Current state:
UPDATING"). So the script waits until the agent has no running operation
before deploying, and with --ci, if the deploy still fails, waits again and
retries once.

Run from the project root:
    python scripts/deploy_desk.py               copy + deploy (5 to 10 minutes)
    python scripts/deploy_desk.py --ci          the same, but only update: never create a second agent
    python scripts/deploy_desk.py --stage-only  copy only (to run it locally)
    python scripts/deploy_desk.py --status      check a deploy still running
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DESK = ROOT / "desk_runtime"
PACKAGES = ("bima_buddy", "claims_desk")
REGION = "us-central1"
SERVICE_NAME = "bima-claims-desk"


def stage() -> None:
    """Copies the agent packages into desk_runtime/ (fresh copies each time)."""
    for name in PACKAGES:
        target = DESK / name
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(ROOT / name, target, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".adk"))
        print(f"copied {name}/ -> desk_runtime/{name}/")


def _gcloud(*args: str) -> str:
    gcloud = shutil.which("gcloud") or shutil.which("gcloud.cmd")
    out = subprocess.run([gcloud, *args], capture_output=True, text=True, check=True)
    return out.stdout.strip()


def gcloud_project() -> str:
    """GCP_PROJECT (set in GitHub Actions), else the gcloud default project."""
    return os.getenv("GCP_PROJECT") or _gcloud("config", "get-value", "project")


def _get(path: str, project: str) -> dict:
    """GET on the Agent Platform API (v1beta1), with the gcloud login."""
    request = urllib.request.Request(f"https://{REGION}-aiplatform.googleapis.com/v1beta1/{path}", headers={
        "Authorization": f"Bearer {_gcloud('auth', 'print-access-token')}",
        "x-goog-user-project": project,
    })
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)


def find_desk(project: str) -> str | None:
    """Resource name of the Agent Runtime agent named SERVICE_NAME, or None."""
    query = urllib.parse.urlencode({"filter": f'display_name="{SERVICE_NAME}"'})
    engines = _get(f"projects/{project}/locations/{REGION}/reasoningEngines?{query}", project)
    engines = engines.get("reasoningEngines", [])
    return engines[0]["name"] if engines else None


def wait_until_idle(name: str, project: str, timeout_s: int = 1200) -> None:
    """Waits while an update of the agent is still running (Agent Runtime refuses a second one)."""
    deadline = time.time() + timeout_s
    while True:
        operations = _get(f"{name}/operations?pageSize=10", project).get("operations", [])
        running = [o["name"].rsplit("/", 1)[-1] for o in operations if not o.get("done")]
        if not running:
            return
        if time.time() > deadline:
            sys.exit(f"The agent is still updating after {timeout_s} s (operations {running}).")
        print(f"waiting: an earlier update is still running ({', '.join(running)})", flush=True)
        time.sleep(30)


def remember_desk(name: str) -> None:
    """Writes the agent's ID where agents-cli looks for it, so deploy updates it."""
    path = DESK / "deployment_metadata.json"
    metadata = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    # agents-cli keeps a claim on an update it could not follow to the end;
    # once the agent is idle again (wait_until_idle), that claim is stale.
    metadata.pop("pending_operation", None)
    metadata.update({"remote_agent_runtime_id": name, "deployment_target": "agent_runtime",
                     "is_a2a": True, "language": "python", "agent_directory": "app", "app_name": "app"})
    path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--stage-only", action="store_true", help="copy the packages, do not deploy")
    parser.add_argument("--status", action="store_true", help="check a deploy that is still running")
    parser.add_argument("--ci", action="store_true", help="update the existing agent only (GitHub Actions)")
    args = parser.parse_args()

    agents_cli = shutil.which("agents-cli")
    if args.status:
        sys.exit(subprocess.call([agents_cli, "deploy", "--status"], cwd=DESK))

    stage()
    if args.stage_only:
        return

    project = gcloud_project()
    existing = find_desk(project)
    if existing:
        wait_until_idle(existing, project)
        remember_desk(existing)
        print(f"updating {existing}", flush=True)
    elif args.ci:
        sys.exit(f"No Agent Runtime agent named {SERVICE_NAME} in {project}: deploy once by hand first.")
    command = [
        agents_cli, "deploy",
        "--project", project,
        "--region", REGION,
        "--service-name", SERVICE_NAME,
        "--no-agent-identity",
        "--service-account", f"bima-buddy-sa@{project}.iam.gserviceaccount.com",
        "--update-env-vars", f"GOOGLE_CLOUD_PROJECT={project},GOOGLE_GENAI_USE_ENTERPRISE=true",
        "--no-confirm-project",
    ]
    if args.ci:
        command.append("--update-only")
    print("running:", " ".join(command[1:]), flush=True)
    code = subprocess.call(command, cwd=DESK)
    if code and args.ci and existing:
        print("deploy failed; waiting until the agent is idle, then one retry", flush=True)
        time.sleep(30)
        wait_until_idle(existing, project)
        remember_desk(existing)
        code = subprocess.call(command, cwd=DESK)
    sys.exit(code)


if __name__ == "__main__":
    main()
