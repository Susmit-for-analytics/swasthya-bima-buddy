<!-- Author: Susmit Banerjee -->
<!-- Date: 2026-12-05 -->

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
```

## Run it

Python 3.12 and [uv](https://docs.astral.sh/uv/):

```bash
uv venv .venv --python 3.12 --seed
.venv\Scripts\activate              # Windows (macOS/Linux: source .venv/bin/activate)
uv pip install -r requirements.txt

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

## No .env needed

`config.py` reads your project from your gcloud login and has the model
names built in. Secrets (from a later step) come from Secret Manager.
