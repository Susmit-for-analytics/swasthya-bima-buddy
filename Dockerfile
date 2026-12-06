# Container for the Swasthya-Bima Buddy voice agent.
#
# Build:  docker build -t bima-buddy .
# Run:    see "Run it in Docker" in DEVELOPER_SETUP.md
# Cloud Run builds this same file with `gcloud run deploy --source .`.


# 1. Start from a small official image that already has Python 3.12
#    (the same version we use locally).
FROM python:3.12-slim


# 2. Settings for everything that runs in the container.
#    PYTHONDONTWRITEBYTECODE=1  don't write .pyc cache files (not useful here)
#    PYTHONUNBUFFERED=1         show logs immediately, not in delayed batches
#    PORT=8080                  default port; Cloud Run sets its own PORT
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080


# 3. All following commands run inside /app (created if missing).
WORKDIR /app


# 4. Install the Python packages.
#    Copy only requirements.txt first: Docker caches this slow step and
#    reuses it on the next build as long as requirements.txt is unchanged,
#    even if the code changed.
#    --no-cache-dir  don't keep pip's download cache in the image (smaller image)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt


# 5. Copy our code: the server entry point and the agent package.
#    Nothing else is needed at runtime (.dockerignore keeps the rest out).
COPY main.py .
COPY bima_buddy/ bima_buddy/


# 6. Don't run as root. Create a normal user (id 1000) and switch to it,
#    so the app can read and run the code but not change the system.
RUN useradd --uid 1000 --no-create-home appuser
USER 1000


# 7. Document the port the server listens on.
EXPOSE 8080


# 8. Start the web server when the container starts.
#    uvicorn main:app   run the `app` object from main.py
#    --host 0.0.0.0     accept connections from outside the container
#    --port ${PORT}     listen on the port Cloud Run gives us
#    sh -c              needed so ${PORT} is replaced by its value
#    exec               uvicorn takes over from sh, so a stop signal from
#                       Cloud Run reaches it and it shuts down cleanly
CMD ["sh", "-c", "exec uvicorn main:app --host 0.0.0.0 --port ${PORT}"]
