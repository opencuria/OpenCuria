#!/bin/bash
set -e

echo "==> Running database migrations..."
python manage.py migrate --noinput

echo "==> Collecting static files..."
python manage.py collectstatic --noinput

echo "==> Starting Uvicorn API server (agent execution runs in the execution service)..."
# The explicit `websockets` dependency enables this backend without uvicorn[standard].
# Frame limit: SOCKETIO_MAX_FRAME_BYTES in common/realtime.py (16 MiB).
exec uvicorn config.asgi:application \
    --workers 1 \
    --host 0.0.0.0 \
    --port 8000 \
    --proxy-headers \
    --ws websockets-sansio \
    --ws-max-size $((16 * 1024 * 1024)) \
    --ws-max-queue 32 \
    --lifespan on
