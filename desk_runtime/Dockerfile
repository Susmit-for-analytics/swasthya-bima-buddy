# The Claims Desk container, built by Agent Runtime on `agents-cli deploy`.
# scripts/deploy_desk.py copies bima_buddy/ and claims_desk/ next to this file
# first (they are not kept here in git).

FROM python:3.12-slim

WORKDIR /code

# Packages first, so Docker caches this slow step.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# The server (app/), the desk agent, and the shared voice-agent package it reuses.
COPY app/ app/
COPY claims_desk/ claims_desk/
COPY bima_buddy/ bima_buddy/

ARG AGENT_VERSION=0.0.0
ENV AGENT_VERSION=${AGENT_VERSION}

# Run as a non-root user.
RUN useradd --create-home --uid 10001 appuser
USER appuser

EXPOSE 8080
CMD ["uvicorn", "app.fast_api_app:app", "--host", "0.0.0.0", "--port", "8080"]
