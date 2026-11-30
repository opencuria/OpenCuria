#!/bin/sh
# Runs at container start (nginx docker-entrypoint.d) and writes the /config.json
# the SPA loads at boot. Defaults serve web app and API from one origin.
#   VITE_API_BASE_URL  backend API URL (default /api/v1)
#   VITE_WS_BASE_URL   backend Socket.IO origin (default: the page origin)

set -e

API_BASE_URL="${VITE_API_BASE_URL:-/api/v1}"
WS_BASE_URL="${VITE_WS_BASE_URL:-}"

cat > /usr/share/nginx/html/config.json <<EOF
{
  "apiBaseUrl": "${API_BASE_URL}",
  "wsBaseUrl": "${WS_BASE_URL}"
}
EOF

echo "Runtime config written: apiBaseUrl=${API_BASE_URL}, wsBaseUrl=${WS_BASE_URL}"
