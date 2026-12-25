FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    DEBIAN_FRONTEND=noninteractive \
    PORT=10000 \
    MALLOC_ARENA_MAX=2 \
    ENABLE_PLAYWRIGHT=false \
    RENDER=true

WORKDIR /app

# Minimal system certs only (no Chromium / Playwright = ultra-light image & RAM)
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Install Python dependencies
COPY requirements.txt ./
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt

# Copy application source
COPY . .

# Ensure app directory is writable for local cache fallback (db.json)
RUN chmod -R u+rwX /app

EXPOSE 10000

# Single Gunicorn worker with gthread keeps in-memory bot states, logs, OTPs,
# and lightweight HTTP worker threads consistent across all requests.
CMD ["sh", "-c", "exec gunicorn wsgi:app --bind 0.0.0.0:${PORT:-10000} --workers 1 --threads 6 --worker-class gthread --timeout 120 --keep-alive 5 --access-logfile - --error-logfile -"]
