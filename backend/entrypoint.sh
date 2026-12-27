#!/bin/bash
set -e

# install.sh migrates the database before it starts a new release. Started by
# hand, run "python manage.py migrate" first.
echo "==> Starting Uvicorn API server (agent execution runs in the execution service)..."
# The explicit `websockets` dependency enables this backend without uvicorn[standard].
# Frame limit: SOCKETIO_MAX_FRAME_BYTES in common/realtime.py (16 MiB).
# On SIGTERM running requests get 30 seconds; compose.release.yml allows for it.
exec uvicorn config.asgi:application \
    --workers 1 \
    --host 0.0.0.0 \
    --port 8000 \
    --proxy-headers \
    --ws websockets-sansio \
    --ws-max-size $((16 * 1024 * 1024)) \
    --ws-max-queue 32 \
    --lifespan on \
    --timeout-graceful-shutdown 30
