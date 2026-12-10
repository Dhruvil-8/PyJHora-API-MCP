# PyJHora headless API + MCP — Docker Space (port 7860)
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    PORT=7860 \
    LOG_LEVEL=warning

WORKDIR /app

# pyswisseph installs from source (no wheel for this platform): needs a compiler.
RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates \
        build-essential \
        pkg-config \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt

# PyJHora core package (AGPL-3.0, see LICENSE) + API/MCP app.
# Ephemeris data ships inside jhora/data/ephe (Swiss Ephemeris .se1 subset).
COPY jhora/ ./jhora/
COPY app/ ./app/

EXPOSE 7860

# Single worker: PyJHora keeps ayanamsa/node settings in module globals;
# the service layer serializes computation with a lock. Photon lookups are
# async I/O and run outside the compute lock.
# --no-access-log: request lines (incl. /search_city?q=...) are not recorded.
# --log-level warning: only warnings/errors reach the Space logs (debugging).
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "7860", "--workers", "1", "--timeout-keep-alive", "120", "--no-access-log", "--log-level", "warning"]
