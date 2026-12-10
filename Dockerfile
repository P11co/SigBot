FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
# Exact versions from uv.lock (regenerate: uv export --no-dev --no-hashes --no-emit-project -o requirements.lock)
COPY requirements.lock ./
RUN pip install --no-cache-dir -r requirements.lock
COPY pyproject.toml ./
COPY sigbot ./sigbot
COPY evals ./evals
RUN pip install --no-cache-dir --no-deps . \
 && useradd --uid 1000 --no-create-home --shell /usr/sbin/nologin sigbot
# Runs unprivileged. docker-compose.yml sets the uid:gid (PUID/PGID, default 1000:1000) to the owner of
# the mounted data/ and memory/, so they stay writable without root.
USER 1000:1000
CMD ["python", "-m", "sigbot"]
