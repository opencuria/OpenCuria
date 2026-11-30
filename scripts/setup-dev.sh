#!/usr/bin/env bash

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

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

setup_python_component() {
  local component="$1"
  local component_dir="$REPO_ROOT/$component"

  print_section "Setting up ${component} Python environment"

  if [[ ! -d "$component_dir/.venv" ]]; then
    python3 -m venv "$component_dir/.venv"
  fi

  (
    cd "$component_dir"
    source .venv/bin/activate
    python -m pip install --upgrade pip
    pip install -r requirements.txt
  )
}

install_node_deps() {
  print_section "Installing Node dependencies"
  (cd "$REPO_ROOT" && npm ci)
}

write_backend_env() {
  local env_file="$REPO_ROOT/backend/.env"

  # The backend uses production settings unless DJANGO_ENV says otherwise.
  if ! grep -qs '^DJANGO_ENV=' "$env_file"; then
    print_section "Selecting development settings in backend/.env"
    printf 'DJANGO_ENV=development\n' >>"$env_file"
  fi
}

run_backend_migrations() {
  print_section "Applying backend migrations"
  (
    cd "$REPO_ROOT/backend"
    source .venv/bin/activate
    python manage.py migrate
  )
}

install_system_deps() {
  print_section "Installing system build dependencies"

  if ! command -v apt-get >/dev/null 2>&1; then
    printf 'apt-get not found — skipping system dependency install (non-Debian system).\n'
    return 0
  fi

  local -a apt_prefix=()
  if [[ "${EUID}" -ne 0 ]]; then
    if command -v sudo >/dev/null 2>&1; then
      apt_prefix=(sudo)
    else
      printf 'Skipping system dependency install: root or sudo is required for apt-get.\n'
      return 0
    fi
  fi

  # Required to compile libvirt-python and other C-extension packages.
  "${apt_prefix[@]}" apt-get update
  "${apt_prefix[@]}" apt-get install -y \
    build-essential \
    python3-dev \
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
install_node_deps
write_backend_env
run_backend_migrations

print_section "Setup complete"
printf 'Configure runner/.env and start the native QEMU runner.\n'
