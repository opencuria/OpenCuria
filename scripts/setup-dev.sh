#!/usr/bin/env bash

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKEND_ENV="$REPO_ROOT/backend/.env"

print_section() {
  local title="$1"
  printf '\n==> %s\n' "$title"
}

require_command() {
  local command_name="$1"

  if ! command -v "$command_name" >/dev/null 2>&1; then
    printf 'Missing required command: %s\n' "$command_name" >&2
    exit 1
  fi
}

# Run a command as root; fails without root or sudo.
as_root() {
  if [[ "${EUID}" -eq 0 ]]; then
    "$@"
  else
    sudo "$@"
  fi
}

setup_python_component() {
  local component="$1"
  local component_dir="$REPO_ROOT/$component"

  print_section "Setting up ${component} Python environment"

  if [[ ! -d "$component_dir/.venv" ]]; then
    python3 -m venv "$component_dir/.venv"
  fi

  # Images install requirements.txt; development venvs also get the test and lint
  # tools of requirements-dev.txt.
  "$component_dir/.venv/bin/python" -m pip install --upgrade pip
  "$component_dir/.venv/bin/python" -m pip install -r "$component_dir/requirements-dev.txt"
  # What install.sh installs: the exact packages of a release.
  if [[ -f "$component_dir/requirements.lock" ]]; then
    "$component_dir/.venv/bin/python" -m pip install --require-hashes -r "$component_dir/requirements.lock"
  fi
}

install_node_deps() {
  print_section "Installing Node dependencies"
  (cd "$REPO_ROOT" && npm ci)
}

write_backend_env() {
  # The backend uses production settings unless DJANGO_ENV says otherwise.
  if ! grep -qs '^DJANGO_ENV=' "$BACKEND_ENV"; then
    print_section "Selecting development settings in backend/.env"
    printf 'DJANGO_ENV=development\n' >>"$BACKEND_ENV"
  fi
}

# Connect like the backend; prints why that fails.
connect_to_database() {
  (cd "$REPO_ROOT/backend" && .venv/bin/python manage.py shell --verbosity 0 -c '
from django.db import OperationalError, connection
try:
    connection.ensure_connection()
except OperationalError as error:
    raise SystemExit(str(error).strip()) from None' 2>&1)
}

# Create the role and database of the development settings on the local server.
# An existing role keeps its password: it may belong to an installation.
create_local_database() {
  local version cluster port status
  while read -r version cluster port status _; do
    # Nothing starts the server in containers without systemd.
    if [[ "$port" == 5432 && "$status" == down* ]]; then
      as_root pg_ctlcluster "$version" "$cluster" start
    fi
  done < <(pg_lsclusters --no-header)

  # CREATEDB: the tests create databases of their own. The locale sorts like
  # the database of compose.yml.
  (cd / && as_root su postgres -c 'psql -X --quiet -v ON_ERROR_STOP=1') <<'SQL'
SELECT $$CREATE ROLE opencuria LOGIN CREATEDB PASSWORD 'opencuria'$$
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'opencuria') \gexec
SELECT $$CREATE DATABASE opencuria OWNER opencuria
  ENCODING 'UTF8' LOCALE 'C.UTF-8' TEMPLATE template0$$
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'opencuria') \gexec
SQL
}

setup_database() {
  local failure

  print_section "Preparing the development database"
  if connect_to_database >/dev/null; then
    return 0
  fi
  # DB_* name a database of the developer's own: create none next to it.
  if [[ -z "${!DB_@}" ]] && ! grep -qs '^DB_' "$BACKEND_ENV" &&
    command -v pg_lsclusters >/dev/null 2>&1; then
    create_local_database || true # The check below says what is missing.
  fi
  if ! failure="$(connect_to_database)"; then
    printf '%s\n' "$failure" \
      'The backend needs a PostgreSQL database: create the role "opencuria" (password' \
      '"opencuria", CREATEDB for the tests) with a database "opencuria" on' \
      'localhost:5432, or name another one with DB_HOST, DB_PORT, DB_NAME, DB_USER' \
      'and DB_PASSWORD in backend/.env. Then run this script again.' >&2
    exit 1
  fi
}

run_backend_migrations() {
  print_section "Applying backend migrations"
  (cd "$REPO_ROOT/backend" && .venv/bin/python manage.py migrate)
}

install_system_deps() {
  print_section "Installing system packages"

  if ! command -v apt-get >/dev/null 2>&1; then
    printf 'apt-get not found — skipping system dependency install (non-Debian system).\n'
    return 0
  fi

  if [[ "${EUID}" -ne 0 ]] && ! command -v sudo >/dev/null 2>&1; then
    printf 'Skipping system dependency install: root or sudo is required for apt-get.\n'
    return 0
  fi

  # Build tools for libvirt-python and other C extensions, QEMU/libvirt for the
  # runner, PostgreSQL for the backend and Redis, which connects its processes.
  as_root apt-get update
  as_root apt-get install -y \
    build-essential \
    python3-dev \
    python3-venv \
    postgresql \
    redis-server \
    pkg-config \
    libvirt-dev \
    qemu-kvm \
    qemu-utils \
    libvirt-daemon-system \
    libvirt-clients \
    genisoimage
}

require_command python3
require_command npm
# The runner runs on 3.10; the backend needs 3.11 (asyncio.timeout).
if ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
  printf 'The backend needs Python 3.11 or newer (python3 is %s).\n' \
    "$(python3 -c 'import platform; print(platform.python_version())')" >&2
  exit 1
fi
install_system_deps
setup_python_component backend
setup_python_component runner
setup_python_component push-proxy
setup_python_component packages/computer-use
install_node_deps
write_backend_env
setup_database
run_backend_migrations

print_section "Setup complete"
printf 'Start the backend and a local runner as described in README.md (Develop from source).\n'
