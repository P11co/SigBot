# The thinker: Antigravity CLI (agy) behind a tiny HTTP server — see thinker/server.py.
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN apt-get update \
 && apt-get install -y --no-install-recommends curl ca-certificates \
 && rm -rf /var/lib/apt/lists/*
# Google's official installer, binary into /usr/local/bin (rebuild the image to update agy).
RUN curl -fsSL https://antigravity.google/cli/install.sh -o /tmp/install.sh \
 && HOME=/tmp bash /tmp/install.sh --dir /usr/local/bin \
 && rm -rf /tmp/install.sh /tmp/.cache \
 && agy --version
# Its own user; the login lives in /home/thinker (a named volume), nothing else is kept.
RUN useradd --uid 1001 --create-home --shell /bin/bash thinker
USER thinker
WORKDIR /home/thinker
COPY server.py /app/server.py
CMD ["python", "/app/server.py"]
