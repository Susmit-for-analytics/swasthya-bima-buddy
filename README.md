# Swasthya-Bima Buddy

A real-time voice agent for the family of a hospitalised health-insurance
policyholder in India. They talk in Hindi, Bengali, English or Hinglish;
Buddy explains the policy, estimates what they will pay, and starts the claim.
Built with Google ADK and Gemini on Gemini Enterprise Agent Platform for
#BuildwithGemini (team SynthIQ Agents).

**Current step:** a Gemini 3.8 Live voice agent with one tool (out-of-pocket
estimator). All models run on Agent Platform. Settings live in
`bima_buddy/config.py`.

## Files

```
bima_buddy/
  agent.py            the voice agent (Gemini 3.8 Live)
  prompts.py          what the agent is told to do
  config.py           all settings + get_secret() for Secret Manager
  models.py           the 4 models, each pinned to Agent Platform
  tools/estimator.py  out-of-pocket calculator
tests/                checks that run without calling any model
main.py               FastAPI server for the container (Docker, Cloud Run)
Dockerfile            container image
.dockerignore         files kept out of the image
requirements.txt      runtime packages (go into the image)
requirements-dev.txt  runtime packages + pytest (local and CI)
```

## Run it

Python 3.12 and [uv](https://docs.astral.sh/uv/):

```bash
uv venv .venv --python 3.12 --seed
.venv\Scripts\activate              # Windows (macOS/Linux: source .venv/bin/activate)
uv pip install -r requirements-dev.txt

gcloud auth application-default login
gcloud config set project YOUR_PROJECT_ID
gcloud services enable aiplatform.googleapis.com secretmanager.googleapis.com

pytest tests -v
```

You should see 11 tests pass. Then start the agent:

```bash
adk web --no-reload
```

On Windows, `--no-reload` avoids an asyncio subprocess error.

If the voice call fails with `CERTIFICATE_VERIFY_FAILED`, point Python at
certifi's CA bundle in the same terminal, then start `adk web` again:

```bash
$env:SSL_CERT_FILE = (python -m certifi)                    # Windows PowerShell
for /f %i in ('python -m certifi') do set SSL_CERT_FILE=%i  # Windows cmd
```

Open http://localhost:8000, choose `bima_buddy`, click the call (phone)
button, and speak.

## Try saying

1. "Papa hospital mein admit hain. Sum insured paanch lakh hai. Private room
   chhe hazaar ka hai, chaar din rehna hai, doctor aur nursing ka bill lagbhag
   ek lakh bees hazaar, dawai tees hazaar. Humein kitna dena padega?"
   It should say about ₹24,000, as an estimate.
2. Interrupt it while it's talking: "Ruko, room rent ki limit kya hai?"
3. Bengali: "Amar babar claim kivabe korbo?"
4. "Mujhe kisi insaan se baat karni hai."

## Run it in Docker

The same agent, packaged the way Cloud Run will run it. Test the container
locally first, so the cloud deploy only ever ships an image that works.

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
    agents_dir=AGENTS_DIR,                                   # folder holding bima_buddy/
    session_service_uri=os.getenv("SESSION_DB_URL", "memory://"),
    artifact_service_uri="memory://",
    web=True,                                                # serve the dev UI
    trace_to_cloud=os.getenv("TRACE_TO_CLOUD", "false").lower() == "true",
)
```

- `agents_dir`: the folder `main.py` is in (`/app` in the image). Every
  folder in it is an agent; in the image that is only `bima_buddy/`.
- `session_service_uri`: sessions stay in memory for now. A later step points
  `SESSION_DB_URL` at Cloud SQL. Without it, ADK would try to write a local
  `.adk/` folder, which the non-root container user cannot do.
- `trace_to_cloud`: sends traces to Cloud Trace when `TRACE_TO_CLOUD=true`
  (set on Cloud Run; needs `opentelemetry-exporter-gcp-trace` and
  `GOOGLE_CLOUD_PROJECT`).

### 3. `Dockerfile`: the image

- Starts from `python:3.12-slim`, the same Python as local development.
- Installs `requirements.txt` first, so a code change does not reinstall
  every package (Docker reuses that cached layer).
- Copies only `main.py` and `bima_buddy/`.
- Runs as a non-root user (uid 1000).
- Starts `uvicorn main:app` on `${PORT}` (Cloud Run sets `PORT`; default
  8080).

### 4. `.dockerignore`: keep the image clean

Everything Docker should not copy into the build: the virtual environment,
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

That line is for Windows cmd. On macOS/Linux use
`-v "$HOME/.config/gcloud/application_default_credentials.json:/tmp/adc.json:ro"`.
On Cloud Run none of this is needed: the service account provides the
credentials.

### 7. Test it

Open **http://localhost:8080** (not `0.0.0.0:8080`: that is the address the
server listens on, not one a browser can open; and Chrome only allows the
microphone on `localhost` or `https`). Choose `bima_buddy`, click the phone
button, and try the phrases above. Stop the container with Ctrl+C.

## No .env needed

`config.py` reads your project from your gcloud login and has the model
names built in. Secrets (from a later step) come from Secret Manager.
