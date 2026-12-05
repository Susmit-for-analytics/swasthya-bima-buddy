# Container for the Swasthya-Bima Buddy voice agent.
#
# Build and run locally (see README for the credentials mount):
#   docker build -t bima-buddy .
#   docker run --rm -p 8080:8080 bima-buddy
# Cloud Run builds this same file with `gcloud run deploy --source .`.

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080

WORKDIR /app

# Dependencies first, so code changes don't reinstall them.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Only what the server needs: the entry point and the agent package.
COPY main.py .
COPY bima_buddy/ bima_buddy/

# Run as a non-root user.
RUN useradd --uid 1000 --no-create-home appuser
USER 1000

EXPOSE 8080

# Shell form so ${PORT} expands; exec so uvicorn gets stop signals directly.
CMD ["sh", "-c", "exec uvicorn main:app --host 0.0.0.0 --port ${PORT}"]
