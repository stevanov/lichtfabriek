# Lichtfabriek console. Build from the repo root:
#   docker build -f console/Dockerfile -t lichtfabriek-console .
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY console/requirements.txt console/requirements.txt
RUN pip install --no-cache-dir -r console/requirements.txt

COPY VERSION ./
COPY shared/ shared/
COPY console/ console/

# an unprivileged user that owns nothing but the data directory
RUN useradd --system --uid 10001 --no-create-home console \
    && mkdir -p /app/data \
    && chown console:console /app/data
USER console
VOLUME /app/data
EXPOSE 5001

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:5001/healthz', timeout=3)"]

# One worker: the console keeps its MQTT connection, publish counter and rate
# limits in the process. Threads serve concurrent requests.
# PAYLOAD_KEY and the other secrets come in at runtime (env_file / secrets),
# never from the image (V9).
CMD ["gunicorn", "--bind", "0.0.0.0:5001", "--workers", "1", "--threads", "8", \
     "--access-logfile", "-", "--no-control-socket", "console.wsgi:app"]
