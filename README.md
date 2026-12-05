# Swasthya-Bima Buddy

A real-time voice agent for the family of a hospitalised health-insurance
policyholder in India. They talk in Hindi, Bengali, English or Hinglish;
Buddy explains the policy, estimates what they will pay, and starts the claim.
Built with Google ADK and Gemini on Gemini Enterprise Agent Platform for
#BuildwithGemini (team SynthIQ Agents).

**Where it stands:** a Gemini 3.8 Live voice agent with one tool, the
out-of-pocket estimator. It runs locally, in Docker, and on Cloud Run.
All models run on Agent Platform; settings live in `bima_buddy/config.py`.

## Contents

1. [Files](#files)
2. [Run it locally](#run-it-locally)
3. [Try saying](#try-saying)
4. [Run it in Docker](#run-it-in-docker)
5. [Deploy to Cloud Run](#deploy-to-cloud-run)

## Files

```
bima_buddy/             the agent package
  agent.py              the voice agent (Gemini 3.8 Live)
  prompts.py            what the agent is told to do
  config.py             all settings + get_secret() for Secret Manager
  models.py             the 4 models, each pinned to Agent Platform
  tools/estimator.py    out-of-pocket calculator
tests/                  checks that run without calling any model
conftest.py             lets pytest import bima_buddy

main.py                 web server for the container (Docker, Cloud Run)
Dockerfile              how the container image is built
.dockerignore           files kept out of the image
requirements.txt        packages the app needs (go into the image)
requirements-dev.txt    the same + pytest (local and CI)

deploy.sh               deploys to Cloud Run
.github/workflows/
  deploy.yml            GitHub Actions: test, then deploy on push to main
.gcloudignore           files not uploaded when deploying
.gitattributes          keeps .sh files on Linux line endings
```

## Run it locally

You need Python 3.12, [uv](https://docs.astral.sh/uv/) and the
[gcloud CLI](https://cloud.google.com/sdk/docs/install).

**1. Create a virtual environment and install packages.**

```bash
uv venv .venv --python 3.12 --seed
.venv\Scripts\activate              # Windows (macOS/Linux: source .venv/bin/activate)
uv pip install -r requirements-dev.txt
```

**2. Log in to Google Cloud.** The app uses your login (Application Default
Credentials) to call Gemini. No API key and no `.env` file are needed:
`config.py` reads the project from your gcloud login and has the model names
built in. Secrets (from a later step) come from Secret Manager.

```bash
gcloud auth application-default login
gcloud config set project YOUR_PROJECT_ID
gcloud services enable aiplatform.googleapis.com secretmanager.googleapis.com
```

**3. Run the tests.** You should see 11 tests pass. They make no model calls.

```bash
pytest tests -v
```

**4. Start the agent.**

```bash
adk web --no-reload
```

On Windows, `--no-reload` avoids an asyncio subprocess error.

Open **http://localhost:8000**, choose `bima_buddy`, click the call (phone)
button, and speak.

If the voice call fails with `CERTIFICATE_VERIFY_FAILED`, point Python at
certifi's CA bundle in the same terminal, then start `adk web` again:

```bash
$env:SSL_CERT_FILE = (python -m certifi)                    # Windows PowerShell
for /f %i in ('python -m certifi') do set SSL_CERT_FILE=%i  # Windows cmd
```

## Try saying

1. "Papa hospital mein admit hain. Sum insured paanch lakh hai. Private room
   chhe hazaar ka hai, chaar din rehna hai, doctor aur nursing ka bill lagbhag
   ek lakh bees hazaar, dawai tees hazaar. Humein kitna dena padega?"
   It should say about ₹24,000, as an estimate.
2. Interrupt it while it's talking: "Ruko, room rent ki limit kya hai?"
3. Bengali: "Amar babar claim kivabe korbo?"
4. "Mujhe kisi insaan se baat karni hai."

## Run it in Docker

The same agent, packaged the way Cloud Run runs it. Testing the container
locally first means the cloud deploy only ever ships an image that works.

### 1. Install Docker

Install [Docker Desktop](https://www.docker.com/products/docker-desktop/),
start it, and wait until it shows "Engine running". Check with:

```bash
docker --version
```

### 2. `main.py`: the server

`adk web` is a dev command; in a container we start the server ourselves.
ADK's `get_fast_api_app()` builds the same FastAPI app that `adk web` runs:
the dev UI plus the `/run_live` WebSocket behind the phone button.

```python
app = get_fast_api_app(
    agents_dir=AGENTS_DIR,                       # folder holding bima_buddy/
    allow_origins=["http://localhost:8080"],     # see "Test" in Step 2 below
    session_service_uri=os.getenv("SESSION_DB_URL", "memory://"),
    artifact_service_uri="memory://",
    web=True,                                    # serve the dev UI
    trace_to_cloud=os.getenv("TRACE_TO_CLOUD", "false").lower() == "true",
)
```

| Argument | What it does |
|---|---|
| `agents_dir` | the folder `main.py` is in (`/app` in the image). Every folder in it is an agent; in the image that is only `bima_buddy/`. |
| `allow_origins` | lets the browser page work through the `gcloud run services proxy` (explained in Step 2). |
| `session_service_uri` | where conversations are stored. `memory://` keeps them in the server's memory for now; a later step points `SESSION_DB_URL` at Cloud SQL. |
| `artifact_service_uri` | where files (such as an e-card photo) are stored; in memory for now. |
| `web=True` | serves the dev UI page. With `False` there would be only the API. |
| `trace_to_cloud` | sends traces to Cloud Trace when the env var `TRACE_TO_CLOUD` is `true` (set on Cloud Run, off locally). |

### 3. `Dockerfile`: the image

The file is commented step by step. In short:

- Starts from `python:3.12-slim`, the same Python as local development.
- Installs `requirements.txt` first, so a code change doesn't reinstall
  every package (Docker reuses that cached layer).
- Copies only `main.py` and `bima_buddy/`.
- Runs as a normal user (uid 1000), not root.
- Starts `uvicorn main:app` on `${PORT}` (Cloud Run sets `PORT`; default
  8080).

### 4. `.dockerignore`: keep the image clean

Lists what Docker must not copy into the image: the virtual environment,
`.git`, `.env`, caches, tests and local notes. This keeps the image small and
makes sure no local file or secret ends up inside it.

### 5. Build the image

From the project root:

```bash
docker build -t bima-buddy .
```

### 6. Run the container

The container has no gcloud login of its own, so mount your Application
Default Credentials read-only and tell it the project:

```bat
docker run --rm -p 8080:8080 -e GOOGLE_CLOUD_PROJECT=YOUR_PROJECT_ID -e GOOGLE_APPLICATION_CREDENTIALS=/tmp/adc.json -v "%APPDATA%\gcloud\application_default_credentials.json:/tmp/adc.json:ro" bima-buddy
```

- `-p 8080:8080`: your laptop's port 8080 goes to the container's port 8080.
- `-e ...`: environment variables for the app inside the container.
- `-v ...:ro`: shares your credentials file with the container, read-only.

That line is for Windows cmd. On macOS/Linux use
`-v "$HOME/.config/gcloud/application_default_credentials.json:/tmp/adc.json:ro"`.
On Cloud Run none of this is needed: the service account provides the
credentials.

### 7. Test it

Open **http://localhost:8080**. Don't use `0.0.0.0:8080`: that is the
address the server listens on, not one a browser can open, and Chrome only
allows the microphone on `localhost` or `https`. Choose `bima_buddy`, click
the phone button, and try the phrases above. Stop the container with Ctrl+C.

## Deploy to Cloud Run

Four steps, done in this order:

| Step | What | Where | Status |
|---|---|---|---|
| 1 | One-time GCP setup: runtime service account, roles, image repository | terminal | done |
| 2 | `deploy.sh` and a first deploy by hand, then test on Cloud Run | terminal | done |
| 3 | Workload Identity Federation + deployer service account | terminal | done |
| 4 | GitHub Actions: run tests, then deploy on every push to `main` | GitHub | next |

The first deploy is done by hand, so that if something fails we know whether
the problem is the app or the CI.

### Step 1: one-time GCP setup

Commands are for Windows cmd. `set` variables last only for the current
window, so keep it open (macOS/Linux: `export PROJECT=...` and `$PROJECT`).

**Variables used below.** Find your project number with
`gcloud projects describe YOUR_PROJECT_ID --format="value(projectNumber)"`.

```bat
set PROJECT=YOUR_PROJECT_ID
set REGION=us-central1
set RUNTIME_SA=bima-buddy-sa@%PROJECT%.iam.gserviceaccount.com
set COMPUTE_SA=YOUR_PROJECT_NUMBER-compute@developer.gserviceaccount.com
```

- `REGION`: Cloud Run runs in `us-central1`, the same region as the Gemini
  Live model, so voice audio takes the shortest path.
- `RUNTIME_SA`: the service account Cloud Run will run the app as.
- `COMPUTE_SA`: the default compute service account; Cloud Build uses it to
  build the image during a `--source` deploy.

**1a. Enable the APIs.**

```bat
gcloud services enable aiplatform.googleapis.com secretmanager.googleapis.com run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com cloudtrace.googleapis.com logging.googleapis.com iam.googleapis.com iamcredentials.googleapis.com sts.googleapis.com --project %PROJECT%
```

Gemini (`aiplatform`), secrets, Cloud Run, Cloud Build, image storage,
tracing and logging. `iam`, `iamcredentials` and `sts` (Security Token
Service) are what Workload Identity Federation uses in Step 3 to swap a
GitHub login for a short-lived Google token. Already-enabled APIs are skipped.

**1b. Create the runtime service account.**

```bat
gcloud iam service-accounts create bima-buddy-sa --display-name "Swasthya-Bima Buddy runtime" --project %PROJECT%
```

Cloud Run would otherwise run as the default compute account, which has broad
Editor rights. A dedicated account gets only the roles the app needs.

**1c. Give the runtime account only what the app needs.**

```bat
for %r in (roles/aiplatform.user roles/secretmanager.secretAccessor roles/cloudtrace.agent roles/logging.logWriter) do gcloud projects add-iam-policy-binding %PROJECT% --member serviceAccount:%RUNTIME_SA% --role %r --condition=None --format=none
```

| Role | Why |
|---|---|
| `roles/aiplatform.user` | call Gemini models on Agent Platform |
| `roles/secretmanager.secretAccessor` | read secrets through `get_secret()` |
| `roles/cloudtrace.agent` | write traces to Cloud Trace |
| `roles/logging.logWriter` | write logs to Cloud Logging |

- `for %r in (...) do ...` runs the same command once per role (cmd syntax;
  in a `.bat` file write `%%r`).
- `--condition=None` adds a plain binding with no IAM condition, so gcloud
  doesn't stop to ask.
- `--format=none` hides the full policy that gcloud would otherwise print.

**1d. Let Cloud Build build the image.**

```bat
gcloud projects add-iam-policy-binding %PROJECT% --member serviceAccount:%COMPUTE_SA% --role roles/run.builder --condition=None --format=none
```

`gcloud run deploy --source .` uploads the code and Cloud Build turns it into
an image with our `Dockerfile`, running as the compute service account.
`roles/run.builder` (Cloud Run Builder) gives it the build, storage and
logging permissions that this needs.

**1e. Create the image repository.**

```bat
gcloud artifacts repositories create cloud-run-source-deploy --repository-format docker --location %REGION% --project %PROJECT%
```

Source deploys push the built image to an Artifact Registry repository with
this exact name. gcloud would offer to create it on the first deploy, but
creating it now avoids that prompt, which would block an automated deploy.

**Check.** This should list the four roles from 1c:

```bat
gcloud projects get-iam-policy %PROJECT% --flatten="bindings[].members" --filter="bindings.members:bima-buddy-sa" --format="value(bindings.role)"
```

- `--flatten="bindings[].members"`: one row per (role, member) pair.
- `--filter=...`: keep only rows for `bima-buddy-sa`.
- `--format="value(bindings.role)"`: print just the role names.

### Step 2: first deploy by hand

Three files make the deploy:

- **`deploy.sh`**: one `gcloud run deploy --source .` command. gcloud
  uploads the folder, Cloud Build builds the image with our `Dockerfile`,
  pushes it to `cloud-run-source-deploy`, and Cloud Run starts a new revision.
  GitHub Actions runs this same script in Step 4.
- **`.gcloudignore`**: what gcloud does not upload (`.git`, `tests/`, and
  everything in `.gitignore`, such as the venv and `.env`).
- **`.gitattributes`**: keeps `.sh` files on Linux line endings even on a
  Windows checkout; with Windows endings bash fails on `\r`.

The flags in `deploy.sh`:

| Flag | Why |
|---|---|
| `--source .` | build from this folder using our `Dockerfile` |
| `--service-account bima-buddy-sa@...` | run as the Step 1 account, with only its four roles |
| `--no-allow-unauthenticated` | private service: every request needs an IAM identity |
| `--timeout 3600` | a voice call is one long WebSocket request; the 5-minute default would cut it (60 min is the maximum) |
| `--session-affinity` | keep a caller on the same instance, because sessions are in memory for now |
| `--memory 2Gi --cpu 2` | room for audio streaming and the ADK server |
| `--concurrency 20` | at most 20 calls per instance (default 80; each call holds a WebSocket and streams audio) |
| `--max-instances 5` | caps the cost |
| `--set-env-vars GOOGLE_CLOUD_PROJECT=...,TRACE_TO_CLOUD=true` | project for Cloud Trace, and turns tracing on in `main.py` |
| `--quiet` | never stop to ask a question (required in CI) |

`set -euo pipefail` at the top makes the script stop at the first failing
command instead of carrying on. The project comes from `GCP_PROJECT` if set
(GitHub Actions sets it), otherwise from your gcloud config.

**Deploy** (about 3 to 5 minutes):

```bat
"C:\Program Files\Git\bin\bash.exe" deploy.sh
```

On Windows cmd, plain `bash` starts WSL, which does not have your gcloud
login, so call Git Bash by its full path. On macOS/Linux: `bash deploy.sh`.
It ends with `Service [bima-buddy] revision [...] has been deployed` and the
service URL.

**Test.** The service is private, so opening its URL directly gives
`403 Forbidden`. The gcloud proxy forwards requests from your machine and
signs each one with your gcloud login:

```bat
gcloud run services proxy bima-buddy --region us-central1 --project %PROJECT% --port 8080
```

Open **http://localhost:8080** (press Ctrl+F5 after a redeploy so Chrome
doesn't reuse old files), choose `bima_buddy`, click the phone button and
speak. Stop the proxy with Ctrl+C.

- **First time:** gcloud asks to install the `cloud-run-proxy` component. If
  gcloud is installed under `C:\Program Files`, run
  `gcloud components install cloud-run-proxy` once in a cmd window opened
  with **Run as administrator**, then start the proxy in your normal window.
- **Why `main.py` sets `allow_origins`:** ADK rejects browser requests whose
  `Origin` header doesn't match the request's host. Through the proxy the
  browser's origin is `http://localhost:8080` but Cloud Run sees its `run.app`
  host, so without this line the dev UI's scripts get `403` and the page
  stays black. Other origins are still rejected.

**Check the logs** if something looks wrong:

```bat
gcloud logging read "resource.type=cloud_run_revision AND resource.labels.service_name=bima-buddy" --project %PROJECT% --limit 20 --freshness 30m --format="value(timestamp,severity,textPayload)"
```

### Step 3: Workload Identity Federation + deployer service account

**The idea.** GitHub Actions must log in to Google Cloud to deploy. The old
way is a service-account JSON key stored as a GitHub secret: a long-lived
password that can leak. Workload Identity Federation (WIF) needs no key:

1. GitHub gives every workflow run a signed ID token that says "I am repo
   `OWNER/REPO`, branch `main`".
2. Google's Security Token Service checks GitHub's signature and our rules.
3. If they match, it returns a short-lived Google token (about an hour) for
   the `deployer` service account, and the workflow deploys with it.

Commands are for Windows cmd. Type each `set` line separately (pasting them
all as one line puts everything into the first variable).

```bat
set PROJECT=YOUR_PROJECT_ID
set PROJECT_NUMBER=YOUR_PROJECT_NUMBER
set REPO=YOUR_GITHUB_USER/swasthya-bima-buddy
set DEPLOYER_SA=deployer@%PROJECT%.iam.gserviceaccount.com
set RUNTIME_SA=bima-buddy-sa@%PROJECT%.iam.gserviceaccount.com
set COMPUTE_SA=%PROJECT_NUMBER%-compute@developer.gserviceaccount.com
```

**3a. Create the deployer service account,** the identity GitHub Actions
acts as. It is separate from the runtime account: one deploys, the other runs
the app.

```bat
gcloud iam service-accounts create deployer --display-name "GitHub Actions deployer" --project %PROJECT%
```

**3b. Let it deploy from source.**

```bat
for %r in (roles/run.sourceDeveloper roles/serviceusage.serviceUsageConsumer) do gcloud projects add-iam-policy-binding %PROJECT% --member serviceAccount:%DEPLOYER_SA% --role %r --condition=None --format=none
```

| Role | Why |
|---|---|
| `roles/run.sourceDeveloper` | upload the source, start a Cloud Build, create or update the Cloud Run service |
| `roles/serviceusage.serviceUsageConsumer` | use the project's enabled APIs |

It deliberately has no `run.admin`, so it cannot change who may call the
service. `deploy.sh` still passes `--no-allow-unauthenticated`; for the
deployer gcloud only prints a warning there, and the service stays private.

**3c. Let it "act as" the two accounts a deploy uses.**

```bat
for %s in (%RUNTIME_SA% %COMPUTE_SA%) do gcloud iam service-accounts add-iam-policy-binding %s --member serviceAccount:%DEPLOYER_SA% --role roles/iam.serviceAccountUser --project %PROJECT% --format=none
```

A deploy says "run the service as `bima-buddy-sa`" and "build as the compute
account". Google checks that whoever says so may use those accounts:
`roles/iam.serviceAccountUser` on each one, and only on those two.

**3d. Create the identity pool,** a container in your project for identities
from outside Google (here, GitHub workflows).

```bat
gcloud iam workload-identity-pools create gh-pool --location global --display-name "GitHub Actions" --project %PROJECT%
```

**3e. Create the provider:** trust GitHub's tokens, but only from this repo.

```bat
gcloud iam workload-identity-pools providers create-oidc gh-provider --location global --workload-identity-pool gh-pool --display-name "GitHub" --issuer-uri "https://token.actions.githubusercontent.com" --attribute-mapping "google.subject=assertion.sub,attribute.repository=assertion.repository" --attribute-condition "assertion.repository=='%REPO%'" --project %PROJECT%
```

- `--issuer-uri`: GitHub's token issuer; Google fetches its public keys to
  check signatures.
- `--attribute-mapping`: copies fields from GitHub's token into Google
  attributes. `assertion.repository` is the `OWNER/REPO` claim.
- `--attribute-condition`: tokens from any other repository are rejected,
  even another repository of the same owner.

**Tighten it to the `main` branch.** Only `main` deploys, so reject tokens
from every other branch too:

```bat
gcloud iam workload-identity-pools providers update-oidc gh-provider --location global --workload-identity-pool gh-pool --attribute-condition "assertion.repository=='%REPO%' && assertion.ref=='refs/heads/main'" --project %PROJECT%
```

`assertion.ref` is the branch in GitHub's token. A workflow on any other
branch, or on a pull request, can no longer get a Google token at all.

**3f. Let workflows from this repo use the deployer account.**

```bat
gcloud iam service-accounts add-iam-policy-binding %DEPLOYER_SA% --role roles/iam.workloadIdentityUser --member "principalSet://iam.googleapis.com/projects/%PROJECT_NUMBER%/locations/global/workloadIdentityPools/gh-pool/attribute.repository/%REPO%" --project %PROJECT% --format=none
```

`principalSet://.../attribute.repository/OWNER/REPO` means "every workflow
run from this repository". `roles/iam.workloadIdentityUser` lets them
exchange their GitHub token for the deployer's Google token.

**3g. Print the provider's full name** (needed in Step 4):

```bat
gcloud iam workload-identity-pools providers describe gh-provider --location global --workload-identity-pool gh-pool --project %PROJECT% --format="value(name)"
```

It prints
`projects/YOUR_PROJECT_NUMBER/locations/global/workloadIdentityPools/gh-pool/providers/gh-provider`.
A new pool can take a few minutes before it accepts tokens.

### Step 4: GitHub Actions

The workflow is `.github/workflows/deploy.yml`:

| Part | What it does |
|---|---|
| `on: push (main)`, `pull_request`, `workflow_dispatch` | runs on every push to `main`, on pull requests, and from a "Run workflow" button |
| `permissions: contents: read, id-token: write` | the workflow may read the code and ask GitHub for the signed ID token used by WIF; nothing else |
| `concurrency` | two deploys of the same branch never run at once; the newer waits |
| job `test` | installs `requirements-dev.txt` on Python 3.12 and runs `pytest tests`. The tests make no model calls, so no Google login is needed |
| job `deploy` | `needs: test`, so it runs only if every test passed, and only for pushes to `main` (not pull requests) |
| `google-github-actions/auth@v3` | the WIF login from Step 3 |
| `google-github-actions/setup-gcloud@v3` | installs gcloud, already logged in |
| `bash deploy.sh` | the same script as the deploy by hand in Step 2 |

**4a. Add three repository variables.** On GitHub, open the repository, then
**Settings > Secrets and variables > Actions > Variables tab > New
repository variable**:

| Name | Value |
|---|---|
| `GCP_PROJECT` | your project ID |
| `WIF_PROVIDER` | the full name printed in 3g |
| `DEPLOYER_SA` | `deployer@YOUR_PROJECT_ID.iam.gserviceaccount.com` |

These are variables, not secrets: none of them is a password. They only say
*which* project and accounts to use. Access is controlled by the WIF rules in
Step 3, which accept only this repository.

On a public repository anyone can read the Actions logs, so the project ID,
service account emails and service URL appear there. They are identifiers,
not credentials: the service is private (`403` without IAM access), and only
a workflow run from this repository's `main` branch can get a Google token.
No key file exists that could leak.

**4b. Push.** Every push to `main` now runs the tests and, if they pass,
deploys:

```bash
git add .
git commit -m "Add GitHub Actions workflow"
git push
```

**4c. Watch it.** Open the **Actions** tab on GitHub. The run shows two jobs,
`test` then `deploy`; click one to see each step's log. When `deploy`
finishes, test the new revision through the proxy as in Step 2.
