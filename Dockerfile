# Production image for the Live Cursor Tracking backend.
#
# Python 3.12 (not 3.14) is used deliberately: the high-concurrency async
# workers (eventlet/gevent) that make a single replica handle thousands of
# WebSocket connections do not yet support 3.13+. Horizontal scaling (Phase 4)
# then multiplies that across replicas behind the load balancer.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

# Install runtime deps first (better layer caching), then the production async
# worker + WSGI server. eventlet is installed here rather than in
# requirements.txt because the dev/test host runs Python 3.14 where it can't be
# imported; the container pins 3.12 so it is safe and desirable here.
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && pip install --no-cache-dir "gunicorn==23.0.0" "eventlet==0.36.1"

COPY app ./app
COPY client ./client
COPY run.py ./

EXPOSE 5000

# One eventlet worker per process (Socket.IO requirement); scale OUT with more
# replicas, not more workers per replica. All replicas share state via the
# Redis message queue + Redis-backed registry, so any of them can serve any
# client. ASYNC_MODE=eventlet is set so create_app() builds an eventlet server.
ENV ASYNC_MODE=eventlet
CMD ["gunicorn", "--worker-class", "eventlet", "--workers", "1", \
     "--bind", "0.0.0.0:5000", "--access-logfile", "-", "run:app"]
