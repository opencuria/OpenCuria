# Sourced by install.sh: the backup before an update and the migration of the database.
# shellcheck shell=bash

BACKUP_LIMIT=7200  # seconds a backup may take
MIGRATE_LIMIT=3600 # seconds all tries of the migration may take
MIGRATE_TRIES=5
# What another try can get past: a table that a running transaction holds, or a
# database that restarts.
MIGRATE_RETRY='lock timeout|deadlock detected|could not connect|connection (refused|to server|was closed|timed out)|server closed the connection|starting up|shutting down|recovery mode'

database_size_mb() {
  database_exec db psql -U "$(db_user)" -d "$(db_name)" -AtXc \
    'SELECT pg_database_size(current_database()) / 1048576' 2>/dev/null | grep -E '^[0-9]+$' || printf 0
}

# A dump whose installer was killed goes on in the container and holds a lock on every
# table, which a migration would wait for.
end_leftover_dump() {
  container_running "$(infra_container db)" || return 0
  database_exec db psql -U "$(db_user)" -d "$(db_name)" -AtXqc \
    "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity WHERE application_name = 'opencuria-backup'" \
    >/dev/null 2>&1 || true
}

step_backup() {
  local file status=0 cause
  ensure_databases
  [[ -n "${JOURNAL[from]}" ]] || return 0 # a new, empty database
  step "Backing up the database"
  install -d -m 700 "${BACKUP_DIR}"
  rm -f "${BACKUP_DIR}"/*.partial
  end_leftover_dump
  file="${BACKUP_DIR}/$(date -u +%Y%m%d-%H%M%S)-${JOURNAL[from]}-${JOURNAL[to]}.dump"
  # The dump must not outlive its limit: it holds locks.
  (umask 077 && timeout --foreground -k 10 "$((BACKUP_LIMIT + 60))" \
    docker container exec -e PGAPPNAME=opencuria-backup "$(infra_container db)" \
    timeout "${BACKUP_LIMIT}" pg_dump -U "$(db_user)" -Fc "$(db_name)" >"${file}.partial") || status=$?
  [[ "${status}" -ne 124 ]] ||
    die "The backup of the database did not finish within $((BACKUP_LIMIT / 60)) minutes."
  if [[ "${status}" -ne 0 ]]; then
    cause="$(grep '^pg_dump: error:' "${LOG_FILE}" | tail -n 1)" || cause="$(tail -n 1 "${LOG_FILE}")"
    die "The backup of the database failed: ${cause}"
  fi
  docker container exec -i "$(infra_container db)" pg_restore -l <"${file}.partial" >/dev/null ||
    die "The backup of the database cannot be read."
  flush "${file}.partial"
  mv "${file}.partial" "${file}"
  flush "${BACKUP_DIR}"
  info "${file} ($(du -h "${file}" | cut -f1))"
}

# prune_backups: the newest ones stay. Of several tries to update one version the first
# stays too: only that one shows the database before any of their migrations.
prune_backups() {
  local files=() file first surplus
  rm -f "${BACKUP_DIR}"/*.partial
  lines_to files "$(find "${BACKUP_DIR}" -maxdepth 1 -name '*.dump' 2>/dev/null | sort)"
  first="$(printf '%s\n' "${files[@]}" | grep -m 1 -F -- "-${JOURNAL[from]}-" || true)"
  surplus=$((${#files[@]} - BACKUPS_KEPT))
  for file in "${files[@]}"; do
    if ((surplus <= 0)); then break; fi
    [[ "${file}" != "${first}" ]] || continue
    rm -f "${file}"
    surplus=$((surplus - 1))
  done
}

# What releases share and compose.yml does not create.
ensure_shared() {
  local volume="${COMPOSE_PROJECT}_backend-runtime"
  docker volume inspect "${volume}" >/dev/null 2>&1 ||
    docker volume create --label "com.docker.compose.project=${COMPOSE_PROJECT}" \
      --label com.docker.compose.volume=backend-runtime "${volume}" >/dev/null
}

# The line of a traceback that says what went wrong; PostgreSQL adds hints below it.
migration_error() {
  { grep -E '^([A-Za-z_]+\.)*[A-Za-z_]*(Error|Exception|[a-z]): ' "$1" || grep . "$1" || true; } |
    grep -vE '^(LINE|HINT|DETAIL|CONTEXT)' | tail -n 1 | cut -c 1-300
}

migrate_container() { printf '%s-migrate' "$(release_project "${JOURNAL[to]}")"; }

# One container of the new image migrates while the old version serves. It waits only
# five seconds for a table, so it never blocks the requests that queue up behind it,
# and every migration is complete or did not happen.
step_migrate() {
  local try=1 out status deadline=$(($(uptime_s) + MIGRATE_LIMIT)) name
  step "Migrating the database"
  ensure_databases
  ensure_shared
  name="$(migrate_container)"
  out="${UPDATE_DIR}/migrate.out"
  while :; do
    docker container rm -f "${name}" >/dev/null 2>&1 || true
    status=0
    LIMIT=$((deadline - $(uptime_s))) release_compose "${JOURNAL[to]}" run --rm --no-deps -T --name "${name}" \
      -e PGOPTIONS='-c lock_timeout=5s' --entrypoint python backend manage.py migrate --noinput \
      >"${out}" 2>&1 || status=$?
    cat "${out}"
    [[ "${status}" -ne 0 ]] || break
    docker container rm -f "${name}" >/dev/null 2>&1 || true
    if (($(uptime_s) + 5 >= deadline)); then
      die "The migration of the database did not finish within $((MIGRATE_LIMIT / 60)) minutes."
    elif ((try >= MIGRATE_TRIES)) || ! grep -qiE "${MIGRATE_RETRY}" "${out}"; then
      while IFS= read -r name; do say "" "    | " "${name}"; done < <(tail -n 8 "${out}" | cut -c 1-300)
      name="$(migration_error "${out}")"
      die "The migration of the database failed (try ${try}): ${name:-it ended with status ${status} and no message}"
    fi
    info "The database is busy; trying again"
    sleep $((try * 5))
    try=$((try + 1))
    wait_for_databases 180 || die "PostgreSQL or Redis does not answer any more."
  done
  rm -f "${out}"
}
