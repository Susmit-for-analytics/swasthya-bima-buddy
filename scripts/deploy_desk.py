"""Deploys the Claims Desk agent to Agent Runtime with agents-cli.

agents-cli deploys one folder, desk_runtime/. The desk's code lives at the
repo root (claims_desk/, and bima_buddy/, which the voice agent shares), so
this script copies both packages into desk_runtime/ (the copies are
git-ignored) and runs `agents-cli deploy` there. That is all it does.

Every deploy updates the same agent, the one named bima-claims-desk, so the
Gemini Enterprise registration keeps working. agents-cli finds it by its ID in
desk_runtime/deployment_metadata.json, or, on a fresh checkout such as
GitHub Actions, by that name.

Run from the project root (any extra flags go to agents-cli deploy):
    python scripts/deploy_desk.py                  copy + deploy (5 to 10 minutes)
    python scripts/deploy_desk.py --update-only    the same, but never create a second agent (CI)
    python scripts/deploy_desk.py --dry-run        copy + print what would run

If the command times out, the deploy keeps going: check it with
    cd desk_runtime && agents-cli deploy --status
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DESK = ROOT / "desk_runtime"


def copy_packages() -> None:
    """Puts fresh copies of bima_buddy/ and claims_desk/ into desk_runtime/."""
    for name in ("bima_buddy", "claims_desk"):
        shutil.rmtree(DESK / name, ignore_errors=True)
        shutil.copytree(ROOT / name, DESK / name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".adk"))


def main() -> None:
    """Copies the packages into desk_runtime/ and runs agents-cli deploy (extra arguments passed on)."""
    copy_packages()
    gcloud = shutil.which("gcloud") or shutil.which("gcloud.cmd")
    project = os.getenv("GCP_PROJECT") or subprocess.check_output(
        [gcloud, "config", "get-value", "project"], text=True).strip()
    command = [
        shutil.which("agents-cli"), "deploy",
        "--project", project,
        "--region", "us-central1",
        "--service-name", "bima-claims-desk",
        "--no-agent-identity",
        "--service-account", f"bima-buddy-sa@{project}.iam.gserviceaccount.com",
        # DB_INSTANCE in full: Agent Runtime gives the container the project
        # NUMBER, and a Cloud SQL connection name needs the project ID.
        "--update-env-vars", f"GOOGLE_CLOUD_PROJECT={project},GOOGLE_GENAI_USE_ENTERPRISE=true,"
        f"DB_INSTANCE={project}:us-central1:bima-buddy-sql-instance",
        "--no-confirm-project",
        *sys.argv[1:],
    ]
    sys.exit(subprocess.call(command, cwd=DESK))


if __name__ == "__main__":
    main()
