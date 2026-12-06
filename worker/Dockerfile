# Book Recommender — ingestion worker image.
#
# A separate application from the web app, but it reuses the app's modules
# (config, db, isbn, observability, models, tools) at runtime via worker/_app_path.
# So the build context is the repo's "Book Recommender/" directory (NOT ./worker),
# and both app/ and worker/ are copied in.
#
#   Build:  docker build -t bookrec-worker -f worker/Dockerfile .
#   Run:    docker run --env-file app/.env \
#             -e DATABASE_URL=postgresql://user:pass@db-host:5432/bookrec bookrec-worker
#
# The repo-root docker-compose.yml wires this up for local dev (db + app + worker).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /srv

# Install deps first for better layer caching. worker/requirements.txt pulls in
# ../app/requirements.txt, so both files must be present before pip runs.
COPY app/requirements.txt app/requirements.txt
COPY worker/requirements.txt worker/requirements.txt
RUN pip install --no-cache-dir -r worker/requirements.txt

# Source: the app package (reused) and the worker package.
COPY app ./app
COPY worker ./worker

# Run as a non-root user.
RUN useradd --create-home appuser && chown -R appuser /srv
USER appuser

# Default: the schedule loop. Override with `--once` for a single run.
CMD ["python", "-m", "worker"]
