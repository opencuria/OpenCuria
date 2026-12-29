#!/usr/bin/env bash

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BACKEND_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
ENV_FILE="${BACKEND_DIR}/.env"
if [[ ! -f "${ENV_FILE}" ]]; then
  ENV_FILE="${BACKEND_DIR}/../.env"
fi
OUTPUT_DIR="/etc/systemd/system"
BACKEND_SERVICE="opencuria-backend.service"
RECOVERY_SERVICE="opencuria-recover-lifecycle.service"
EXECUTION_SERVICE="opencuria-execution.service"
RELEASE=""
RUNNER_SERVICE=""
BACKUP_DIR="/var/backups/opencuria"
BACKUPS_KEPT=3
API_WAIT=120   # seconds a new API gets until it answers
API_SETTLE=10  # ... and one without a known address has to stay up
activate=1
backup=1

usage() {
  cat <<'EOF'
Usage:
  sudo ./backend/systemd/install-recovery-service.sh [OPTIONS]

Installs the API, lifecycle recovery and independent execution workers and updates
them. Check a new version out into a directory of its own, with its own virtualenv, and
run its script: the version before keeps its code, serves meanwhile and comes back when
the new one does not work.

The database is backed up and migrated while everything runs, and this version's API has
to answer on a spare port first; whatever fails until then changes nothing. Then a worker
of this version starts beside the one before, which finishes its runs and ends, and the
API and the recovery service restart. Systemd holds the API's port meanwhile: requests
wait and do not fail. If the new ones do not answer, their previous units and the
previous worker come back. Once the workers change, neither Ctrl-C nor a closed terminal
stops this half way; a run that ends anyway is finished by the next one. Systemd monitors
lifecycle recovery ticks with a watchdog.

The environment file sets where the API listens: API_HOST (127.0.0.1), API_PORT (8000).
To stop the API, stop its .socket too: a request to the port starts it again.
An API unit of your own stays as it is; it has to start this directory's version.

Options:
  --env-file PATH         Backend environment file (backend/.env or ../.env).
  --backend-service NAME  Backend systemd unit (opencuria-backend.service).
  --recovery-service NAME Recovery systemd unit (opencuria-recover-lifecycle.service).
  --execution-service NAME Execution systemd unit (opencuria-execution.service); each
                          release runs as NAME@<release>.service.
  --release ID            Name of this version (src-<commit>, without git dir-<hash of
                          its path>).
  --backup-dir PATH       Database backups, the last 3 (/var/backups/opencuria).
  --no-backup             Migrate without a backup.
  --restart-runner NAME   Also restart this local runner to load updated code.
  --output-dir PATH       Unit destination (/etc/systemd/system).
  --no-activate           Render files only; do not migrate or control services.
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --env-file) ENV_FILE="${2:?--env-file requires a path}"; shift 2 ;;
    --backend-service) BACKEND_SERVICE="${2:?--backend-service requires a name}"; shift 2 ;;
    --recovery-service) RECOVERY_SERVICE="${2:?--recovery-service requires a name}"; shift 2 ;;
    --execution-service) EXECUTION_SERVICE="${2:?--execution-service requires a name}"; shift 2 ;;
    --release) RELEASE="${2:?--release requires an id}"; shift 2 ;;
    --restart-runner) RUNNER_SERVICE="${2:?--restart-runner requires a name}"; shift 2 ;;
    --output-dir) OUTPUT_DIR="${2:?--output-dir requires a path}"; shift 2 ;;
    --backup-dir) BACKUP_DIR="${2:?--backup-dir requires a path}"; shift 2 ;;
    --no-backup) backup=0; shift ;;
    --no-activate) activate=0; shift ;;
    --help|-h) usage; exit 0 ;;
    *) printf 'Unknown argument: %s\n' "$1" >&2; usage >&2; exit 1 ;;
  esac
done

for unit in "${BACKEND_SERVICE}" "${RECOVERY_SERVICE}" "${EXECUTION_SERVICE}"; do
  if [[ ! "${unit}" =~ ^[a-zA-Z0-9_.@-]+\.service$ ]]; then
    printf 'Invalid systemd service name: %s\n' "${unit}" >&2
    exit 1
  fi
done
if [[ -z "${RELEASE}" ]]; then
  RELEASE="$(git -c "safe.directory=*" -C "${BACKEND_DIR}" rev-parse --short=12 HEAD 2>/dev/null || true)"
  if [[ -n "${RELEASE}" ]]; then
    RELEASE="src-${RELEASE}"
  else # Every version has a directory of its own.
    RELEASE="dir-$(realpath "${BACKEND_DIR}" | sha256sum | cut -c 1-12)"
  fi
fi
if [[ ! "${RELEASE}" =~ ^[a-z0-9][a-z0-9._-]*$ ]]; then
  printf 'Invalid release: %s\n' "${RELEASE}" >&2
  exit 1
fi
if [[ -n "${RUNNER_SERVICE}" && ! "${RUNNER_SERVICE}" =~ ^[a-zA-Z0-9_.@-]+\.service$ ]]; then
  printf 'Invalid runner service name: %s\n' "${RUNNER_SERVICE}" >&2
  exit 1
fi
if [[ "${BACKEND_SERVICE}" == "${RECOVERY_SERVICE}" || "${BACKEND_SERVICE}" == "${EXECUTION_SERVICE}" || "${RECOVERY_SERVICE}" == "${EXECUTION_SERVICE}" ]]; then
  printf 'Backend, recovery and execution must use distinct units.\n' >&2
  exit 1
fi
API_SOCKET="${BACKEND_SERVICE%.service}.socket"
EXECUTION_NAME="${EXECUTION_SERVICE%.service}"
EXECUTION_UNIT="${EXECUTION_NAME}@${RELEASE}.service"
if [[ ! -f "${ENV_FILE}" || ! -x "${BACKEND_DIR}/.venv/bin/python" ]]; then
  printf 'A backend environment file and virtualenv are required.\n' >&2
  exit 1
fi
if [[ "${activate}" -eq 1 && "${EUID}" -ne 0 ]]; then
  printf 'Run with sudo to install and activate system services.\n' >&2
  exit 1
fi

# render DIR: the units of this version. An API unit without our first line is the
# administrator's.
render() {
  "${BACKEND_DIR}/.venv/bin/python" - "$1" \
    "${BACKEND_DIR}" "${ENV_FILE}" "${RELEASE}" "${API_HOST}" "${API_PORT}" \
    "${BACKEND_SERVICE}" "${API_SOCKET}" "${RECOVERY_SERVICE}" "${EXECUTION_UNIT}" "${own_api}" <<'PY'
import sys
from pathlib import Path

(output_dir, backend_dir, env_file, release, api_host, api_port,
 backend_unit, api_socket, recovery_unit, execution_unit, own_api) = sys.argv[1:]
output = Path(output_dir)
output.mkdir(parents=True, exist_ok=True)

def escape_path(value: str) -> str:
    return str(Path(value).resolve()).replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")

python = f'"{escape_path(backend_dir)}/.venv/bin/python"'
values = {
    "__BACKEND_DIR__": escape_path(backend_dir),
    "__WORKING_DIR__": str(Path(backend_dir).resolve()).replace("%", "%%"),
    "__ENV_FILE__": str(Path(env_file).resolve()).replace("%", "%%"),
    "__BACKEND_SERVICE__": backend_unit,
    "__API_SOCKET__": api_socket,
    "__API_ADDRESS__": f"[{api_host}]:{api_port}" if ":" in api_host else f"{api_host}:{api_port}",
    "__RELEASE__": release,
    "__API_COMMAND__": f"{python} -m uvicorn config.asgi:application --workers 1"
    " --fd 3 --proxy-headers --ws websockets-sansio"
    f" --ws-max-size {16 * 1024 * 1024} --ws-max-queue 32 --lifespan on"
    " --timeout-graceful-shutdown 30",
}
units = {
    "opencuria-recovery.service": recovery_unit,
    "opencuria-execution@.service": execution_unit,
}
if own_api == "0":
    units["opencuria-backend.service"] = backend_unit
    units["opencuria-backend.socket"] = api_socket
for template_name, unit_name in units.items():
    unit = (Path(backend_dir) / "systemd" / template_name).read_text()
    for name, value in values.items():
        unit = unit.replace(name, value)
    unit_path = output / unit_name
    unit_path.write_text(unit)
    unit_path.chmod(0o644)
dropin = output / (backend_unit + ".d") / "20-lifecycle-recovery.conf"
dropin.parent.mkdir(parents=True, exist_ok=True)
dropin.write_text(f"[Unit]\nWants={recovery_unit} {execution_unit}\n")
dropin.chmod(0o644)
PY
}

env_setting() { # env_setting KEY DEFAULT: a value of the environment file
  "${BACKEND_DIR}/.venv/bin/python" -c 'import sys
from dotenv import dotenv_values
print(dotenv_values(sys.argv[1]).get(sys.argv[2]) or sys.argv[3])' "${ENV_FILE}" "$1" "$2"
}

is_ours() { grep -qs '^# Written by install-recovery-service.sh' "$1"; }

API_HOST="$(env_setting API_HOST 127.0.0.1)"
API_PORT="$(env_setting API_PORT 8000)"
if [[ ! "${API_HOST}" =~ ^[0-9a-fA-F.:]+$ || ! "${API_PORT}" =~ ^[1-9][0-9]{0,4}$ ]]; then
  printf 'API_HOST must be an IP address and API_PORT a port.\n' >&2
  exit 1
fi
own_api=0
api_unit="${OUTPUT_DIR}/${BACKEND_SERVICE}"
if [[ "${activate}" -eq 1 ]]; then
  found="$(systemctl show -p FragmentPath --value "${BACKEND_SERVICE}")"
  api_unit="${found:-${api_unit}}"
fi
if [[ -e "${api_unit}" ]] && ! is_ours "${api_unit}"; then own_api=1; fi

if [[ "${activate}" -eq 0 ]]; then
  render "${OUTPUT_DIR}"
  printf 'Rendered the units of %s in %s\n' "${RELEASE}" "${OUTPUT_DIR}"
  exit 0
fi
if [[ "${own_api}" -eq 1 ]]; then
  serves="$(systemctl show -p WorkingDirectory --value "${BACKEND_SERVICE}")"
  if [[ -n "${serves}" && "$(realpath -m "${serves}")" != "$(realpath "${BACKEND_DIR}")" ]]; then
    printf '%s is a unit of your own and starts the API from %s. Let it start the one from %s first, or remove it: this script then writes one. Nothing was changed.\n' \
      "${BACKEND_SERVICE}" "${serves}" "${BACKEND_DIR}" >&2
    exit 1
  fi
fi
install -d "${OUTPUT_DIR}"
exec 9>"${OUTPUT_DIR}/.opencuria-update.lock"
if ! flock -n 9; then
  printf 'This script already runs on this host. Nothing was changed.\n' >&2
  exit 1
fi
# The units before the switch, until the new ones work: also for the run after a crash.
PREVIOUS="${OUTPUT_DIR}/.opencuria-previous"
STAGING="$(mktemp -d)"
trap 'rm -rf "${STAGING}"' EXIT
render "${STAGING}/new"

run_management() {
  "${BACKEND_DIR}/.venv/bin/python" - "${BACKEND_DIR}" "${ENV_FILE}" "$@" <<'PY'
import os
import subprocess
import sys
from pathlib import Path
from dotenv import dotenv_values

backend_dir, env_file, *arguments = sys.argv[1:]
environment = dict(os.environ)
environment.update({k: v for k, v in dotenv_values(env_file).items() if v is not None})
result = subprocess.run(
    [str(Path(backend_dir) / ".venv/bin/python"), "manage.py", *arguments],
    cwd=backend_dir,
    env=environment,
    check=False,
)
sys.exit(result.returncode)
PY
}

# back_up: before a migration, into BACKUP_DIR, readable by root only.
back_up() {
  local file
  if ! command -v pg_dump >/dev/null; then
    printf 'pg_dump (package postgresql-client) is needed to back up the database; --no-backup goes without. Nothing was changed.\n' >&2
    return 1
  fi
  install -d -m 700 "${BACKUP_DIR}"
  file="${BACKUP_DIR}/$(date -u +%Y%m%d-%H%M%S)-to-${RELEASE}.dump"
  rm -f "${BACKUP_DIR}"/*.partial
  if ! (umask 077 && run_management shell -v 0 -c '
import os, subprocess, sys
from django.db import connection
db = connection.settings_dict
subprocess.run(
    ["pg_dump", "-Fc"],
    env={**os.environ, "PGHOST": db["HOST"], "PGPORT": str(db["PORT"]), "PGUSER": db["USER"],
         "PGPASSWORD": db["PASSWORD"], "PGDATABASE": db["NAME"]},
    stdout=sys.stdout.fileno(), check=True, timeout=3600,
)' >"${file}.partial") || ! pg_restore -l "${file}.partial" >/dev/null; then
    rm -f "${file}.partial"
    printf 'The backup of the database failed. Nothing was changed.\n' >&2
    return 1
  fi
  sync "${file}.partial"
  mv "${file}.partial" "${file}"
  printf 'Backed up the database to %s\n' "${file}"
  find "${BACKUP_DIR}" -maxdepth 1 -name '*-to-*.dump' | sort | head -n "-${BACKUPS_KEPT}" | xargs -r -d '\n' rm -f
}

say() { # a message; the terminal it goes to may be gone
  printf '%s\n' "$*" >&2 || true
}

show_log() { # show_log UNIT...
  local unit units=()
  for unit in "$@"; do units+=(-u "${unit}"); done
  journalctl "${units[@]}" -n 20 --no-pager >&2 || true
}

ask_api() { # ask_api HOST PORT PATH [JSON]: the status of the answer
  timeout -s KILL 10 "${BASH}" -c '
    exec 3<>"/dev/tcp/$1/$2" || exit 1
    method=GET
    [[ -z "$4" ]] || method=POST
    printf "%s\r\n" "${method} $3 HTTP/1.0" "Host: localhost" \
      "Content-Type: application/json" "Content-Length: ${#4}" "" >&3
    printf "%s" "$4" >&3
    read -r _ status _ <&3 && printf "%s" "${status}"' _ "$1" "$2" "$3" "${4:-}" 2>/dev/null
}

uptime_s() { # for deadlines: SECONDS follows the clock, which may jump
  local uptime
  read -r uptime _ </proc/uptime
  printf '%s' "${uptime%%.*}"
}

wait_for_api() { # wait_for_api UNIT HOST PORT [SECONDS]
  local deadline=$(($(uptime_s) + ${4:-${API_WAIT}})) host="$2"
  case "${host}" in 0.0.0.0) host=127.0.0.1 ;; ::) host=::1 ;; esac
  until [[ "$(ask_api "${host}" "$3" /api/v1/health/)" == 200 ]]; do
    (($(uptime_s) < deadline)) || return 1
    sleep 1
  done
  systemctl is-active --quiet "$1"
}

# wait_for_installed_api [SECONDS]: with the address of the units in place, which the
# version before may have another one than.
wait_for_installed_api() {
  local address
  address="$(sed -n 's/^ListenStream=//p' "${OUTPUT_DIR}/${API_SOCKET}")"
  wait_for_api "${BACKEND_SERVICE}" "$(tr -d '[]' <<<"${address%:*}")" "${address##*:}" "$@"
}

# try_api: this version's API answers on a spare port, beside the one that serves, also a
# request that needs the database: the health check asks none.
try_api() {
  local unit="${BACKEND_SERVICE%.service}-trial.service" port answer status=0
  port="$("${BACKEND_DIR}/.venv/bin/python" -c 'import socket
s = socket.socket()
s.bind(("127.0.0.1", 0))
print(s.getsockname()[1])')"
  systemctl stop "${unit}" 2>/dev/null || true # left by an interrupted run
  systemd-run --quiet --collect --unit="${unit}" -p Type=exec -p KillMode=mixed -p TimeoutStopSec=45 \
    -p WorkingDirectory="${BACKEND_DIR}" -p EnvironmentFile="$(realpath "${ENV_FILE}")" \
    -E OPENCURIA_RELEASE="${RELEASE}" -p RuntimeMaxSec=$((API_WAIT + 60)) \
    "${BACKEND_DIR}/.venv/bin/python" -m uvicorn config.asgi:application \
    --workers 1 --host 127.0.0.1 --port "${port}" --ws websockets-sansio --lifespan on \
    --timeout-graceful-shutdown 5 &&
    wait_for_api "${unit}" 127.0.0.1 "${port}" || status=1
  if [[ "${status}" -eq 0 ]]; then
    answer="$(ask_api 127.0.0.1 "${port}" /api/v1/invitations/preview/ \
      '{"token": "installer-check"}')" || true
    [[ "${answer}" =~ ^[234] ]] || status=1
  fi
  [[ "${status}" -eq 0 ]] || show_log "${unit}"
  systemctl stop "${unit}" 2>/dev/null || true
  return "${status}"
}

# The files that the switch of API and recovery changes, saved and put back.
switched_files() {
  printf '%s\n' "${BACKEND_SERVICE}" "${API_SOCKET}" "${RECOVERY_SERVICE}" "${BACKEND_SERVICE}.d/20-lifecycle-recovery.conf"
}

put_unit() { # put_unit FILE TARGET: whole or not at all, also after a power loss
  install -D -m 644 "$1" "$2.new"
  sync "$2.new"
  mv -f "$2.new" "$2"
}

place_units() { # place_units DIR: a file that DIR lacks was not there before
  local file
  # Whether the open port is the one that DIR wants. An interrupted run may have written
  # another one without opening it.
  same_port=0
  if cmp -s "$1/${API_SOCKET}" "${OUTPUT_DIR}/${API_SOCKET}" &&
    cmp -s "${PREVIOUS}/${API_SOCKET}" "${OUTPUT_DIR}/${API_SOCKET}" &&
    systemctl is-active --quiet "${API_SOCKET}"; then
    same_port=1
  fi
  while read -r file; do
    if [[ "${own_api}" -eq 1 && ("${file}" == "${BACKEND_SERVICE}" || "${file}" == "${API_SOCKET}") ]]; then
      continue
    elif [[ -f "$1/${file}" ]]; then
      put_unit "$1/${file}" "${OUTPUT_DIR}/${file}"
    else
      rm -f "${OUTPUT_DIR}/${file}"
    fi
  done < <(switched_files)
  systemctl daemon-reload
}

save_units() {
  local file
  [[ ! -d "${PREVIOUS}" ]] || return 0
  rm -rf "${PREVIOUS}.new"
  install -d -m 700 "${PREVIOUS}.new"
  while read -r file; do
    [[ ! -f "${OUTPUT_DIR}/${file}" ]] || put_unit "${OUTPUT_DIR}/${file}" "${PREVIOUS}.new/${file}"
  done < <(switched_files)
  printf '%s\n' "${RELEASE}" >"${PREVIOUS}.new/release"
  sync "${PREVIOUS}.new/release"
  mv "${PREVIOUS}.new" "${PREVIOUS}"
}

forget_units() { # at once: half of them would later count as all there was
  rm -rf "${PREVIOUS}.new"
  mv "${PREVIOUS}" "${PREVIOUS}.new"
  rm -rf "${PREVIOUS}.new"
}

# settle_cut_off: a run that was cut off right before its end left the units from before
# it, although its version runs and answers: that one is the version before now.
settle_cut_off() {
  local release unit started wants="${OUTPUT_DIR}/${BACKEND_SERVICE}.d/20-lifecycle-recovery.conf"
  release="$(cat "${PREVIOUS}/release" 2>/dev/null)" || return 0
  # The last file of a switch, so all are in place; what runs has to be started from them.
  grep -qsF "${EXECUTION_NAME}@${release}.service" "${wants}" || return 0
  for unit in "${BACKEND_SERVICE}" "${RECOVERY_SERVICE}"; do
    systemctl is-active --quiet "${unit}" || return 0
    started="$(systemctl show --timestamp=unix -p ExecMainStartTimestamp --value "${unit}" 2>/dev/null)"
    [[ "${started}" =~ ^@[0-9]+$ && "${started#@}" -ge "$(stat -c %Y "${wants}")" ]] || return 0
  done
  [[ "${own_api}" -eq 1 ]] || wait_for_installed_api 0 || return 0
  forget_units
}

restart_api() {
  local failed=0
  if [[ "${own_api}" -eq 1 ]]; then
    # A unit of the administrator's own opens the port itself.
    if is_ours "${OUTPUT_DIR}/${API_SOCKET}"; then
      systemctl disable --now "${API_SOCKET}" || true
      rm -f "${OUTPUT_DIR}/${API_SOCKET}"
    fi
  elif [[ "${same_port}" -eq 0 ]]; then
    # Systemd opens a port only while nothing serves it.
    systemctl stop "${API_SOCKET}" "${BACKEND_SERVICE}" 2>/dev/null || true
    systemctl start "${API_SOCKET}" || failed=1
  fi
  systemctl restart "${BACKEND_SERVICE}" "${RECOVERY_SERVICE}" || failed=1
  [[ "${failed}" -eq 0 ]] || return 1
  if [[ "${own_api}" -eq 1 ]]; then
    local deadline=$(($(uptime_s) + API_SETTLE))
    while (($(uptime_s) < deadline)); do
      systemctl is-active --quiet "${BACKEND_SERVICE}" || return 1
      sleep 1
    done
  else
    wait_for_installed_api || return 1
  fi
  systemctl is-active --quiet "${RECOVERY_SERVICE}"
}

# In the shell this is called from: a failure must not end the script here.
restore_old_worker() {
  local release="${worker_before#"${EXECUTION_NAME}@"}"
  say "The worker before gets the work again."
  if [[ -n "${worker_before}" ]]; then
    systemctl start "${worker_before}" || true
    run_management execution_activate "${release%.service}" || true
  fi
  if [[ "${EXECUTION_UNIT}" != "${worker_before}" ]]; then
    systemctl disable --now "${EXECUTION_UNIT}" || true
  fi
  [[ "${unversioned}" -eq 0 ]] || systemctl start "${EXECUTION_SERVICE}" || true
}

migrate() {
  local try=1 output status
  while :; do
    # A migration never waits long for a table that a running request holds: others
    # would queue up behind it.
    status=0
    output="$(PGOPTIONS='-c lock_timeout=5s' run_management migrate --noinput 2>&1)" || status=$?
    printf '%s\n' "${output}"
    [[ "${status}" -ne 0 ]] || return 0
    if ((try >= 5)) || ! grep -qE 'lock timeout|deadlock detected' <<<"${output}"; then return 1; fi
    sleep $((try * 5))
    try=$((try + 1))
  done
}

# wait_for_worker: until the worker of this release has the work. It takes it by itself,
# but stands by when its release had to give it back before, say after a failed update.
wait_for_worker() {
  local deadline=$(($(uptime_s) + 180)) state
  while (($(uptime_s) < deadline)); do
    state="$(run_management execution_status 2>/dev/null | "${BACKEND_DIR}/.venv/bin/python" -c '
import json, sys
workers = json.load(sys.stdin)["workers"]
states = [w["state"] for w in workers if w["alive"] and w["release"] == sys.argv[1]]
print(next((state for state in ("active", "standby") if state in states), ""))
' "${RELEASE}" 2>/dev/null)" || state=""
    if [[ "${state}" == active ]]; then return 0; fi
    [[ "${state}" != standby ]] || run_management execution_activate "${RELEASE}" || true
    sleep 2
  done
  return 1
}

run_management check
if [[ "${backup}" -eq 1 ]] && ! run_management migrate --check >/dev/null 2>&1; then
  back_up || exit 1
fi
if ! migrate; then
  printf 'The migration failed. Nothing else was changed; all services keep running.\n' >&2
  exit 1
fi
if ! try_api; then
  printf 'The API of this version does not answer. Nothing but the database was changed; all services keep running.\n' >&2
  exit 1
fi

settle_cut_off
# Workers of earlier releases, which finish their runs beside the new one.
old_units=()
while read -r unit _; do
  [[ "${unit}" == "${EXECUTION_UNIT}" ]] || old_units+=("${unit}")
done < <(systemctl list-units --plain --no-legend --state=active "${EXECUTION_NAME}@*.service")
# The one that belongs to the API before: others only finish their runs.
worker_before="$(sed -n "s/^Wants=.* \(${EXECUTION_NAME}@.*\)/\1/p" \
  "$([[ -d "${PREVIOUS}" ]] && echo "${PREVIOUS}" || echo "${OUTPUT_DIR}")/${BACKEND_SERVICE}.d/20-lifecycle-recovery.conf" 2>/dev/null)" || true
# Half a switch may leave nothing that serves.
trap '' HUP INT TERM PIPE
say "Switching to ${RELEASE}. This is brought to an end even when the terminal closes."
# LEGACY(single-execution-unit): the one unit from before releases cannot share the work
# with another worker, so it stops first.
unversioned=0
if systemctl is-active --quiet "${EXECUTION_SERVICE}"; then
  unversioned=1
  systemctl stop "${EXECUTION_SERVICE}"
fi

put_unit "${STAGING}/new/${EXECUTION_UNIT}" "${OUTPUT_DIR}/${EXECUTION_UNIT}"
systemctl daemon-reload
if ! systemctl enable "${EXECUTION_UNIT}" || ! systemctl restart "${EXECUTION_UNIT}" || ! wait_for_worker; then
  show_log "${EXECUTION_UNIT}"
  restore_old_worker
  say "The new execution worker did not start. The API was not touched."
  exit 1
fi
save_units
place_units "${STAGING}/new"
if ! restart_api; then
  show_log "${BACKEND_SERVICE}" "${RECOVERY_SERVICE}"
  place_units "${PREVIOUS}"
  restore_old_worker
  if [[ -f "${PREVIOUS}/${RECOVERY_SERVICE}" ]] && restart_api; then
    say "The API or the recovery service of this version does not work. The version before runs again."
    [[ "${own_api}" -eq 0 ]] ||
      say "${BACKEND_SERVICE} is a unit of your own and still starts this version: let it start the one before."
  else
    say "The API or the recovery service does not run. Check: journalctl -u ${BACKEND_SERVICE} -u ${RECOVERY_SERVICE}"
    # There was no version before: do not leave one that starts again and again.
    if [[ ! -f "${PREVIOUS}/${RECOVERY_SERVICE}" ]]; then
      systemctl stop "${RECOVERY_SERVICE}" || true
      [[ "${own_api}" -eq 1 ]] || systemctl stop "${API_SOCKET}" "${BACKEND_SERVICE}" || true
    fi
  fi
  forget_units
  exit 1
fi
systemctl enable "${RECOVERY_SERVICE}"
[[ "${own_api}" -eq 1 ]] || systemctl enable "${API_SOCKET}" "${BACKEND_SERVICE}"
forget_units
# Nothing starts an earlier worker again, neither a reboot nor its own end: this release
# continues its runs.
if [[ "${#old_units[@]}" -gt 0 ]]; then systemctl disable "${old_units[@]}"; fi
for unit in "${old_units[@]}"; do
  [[ -f "${OUTPUT_DIR}/${unit}" ]] || continue
  sed 's/^Restart=.*/Restart=no/' "${OUTPUT_DIR}/${unit}" >"${STAGING}/${unit}"
  put_unit "${STAGING}/${unit}" "${OUTPUT_DIR}/${unit}"
done
if [[ -f "${OUTPUT_DIR}/${EXECUTION_SERVICE}" ]]; then
  systemctl disable "${EXECUTION_SERVICE}" || true
  rm -f "${OUTPUT_DIR}/${EXECUTION_SERVICE}"
fi
for unit in "${OUTPUT_DIR}/${EXECUTION_NAME}"@*.service; do
  unit="${unit##*/}"
  if [[ "${unit}" != "${EXECUTION_UNIT}" ]] && ! systemctl is-active --quiet "${unit}"; then
    systemctl disable "${unit}" 2>/dev/null || true
    rm -f "${OUTPUT_DIR}/${unit}"
  fi
done
systemctl daemon-reload
if [[ -n "${RUNNER_SERVICE}" ]]; then
  systemctl restart "${RUNNER_SERVICE}"
  systemctl is-active --quiet "${RUNNER_SERVICE}"
fi
systemctl show "${BACKEND_SERVICE}" "${RECOVERY_SERVICE}" "${EXECUTION_UNIT}" \
  -p ActiveState -p SubState -p UnitFileState -p WatchdogUSec -p StatusText || true
