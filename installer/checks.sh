# Sourced by install.sh: what has to be true before an update changes anything.
# shellcheck shell=bash

# check_disk: room for the images that are not here yet, the new files and a backup.
check_disk() {
  local _ reference image_mb=0 files_mb="${FILE_SPACE_MB}" dir seen=" " need free fs
  while read -r _ reference; do
    if [[ -z "${reference}" ]] || ! docker image inspect "${reference}" >/dev/null 2>&1; then
      image_mb="${IMAGE_SPACE_MB}"
    fi
  done < <(infra_images; wanted_images)
  # The installed version again makes no backup.
  if [[ -n "${FROM}" && "${FROM}" != "${TARGET_VERSION}" ]] && with_server; then
    files_mb=$((files_mb + $(database_size_mb)))
  fi
  if with_runner; then files_mb=$((files_mb + RUNNER_SPACE_MB)); fi
  # Where images and backups share a file system, both have to fit.
  for dir in "${INSTALL_DIR}" "$(docker info --format '{{.DockerRootDir}}' 2>/dev/null)" /var/lib/containerd; do
    [[ -n "${dir}" && ( -d "${dir}" || "${dir}" == "${INSTALL_DIR}" ) ]] || continue
    fs="$(file_system "${dir}")"
    need="${image_mb}"
    if [[ "${dir}" == "${INSTALL_DIR}" ]]; then
      need="${files_mb}"
      seen=" ${fs} "
    elif [[ "${seen}" == *" ${fs} "* ]]; then
      need=$((image_mb + files_mb))
    fi
    free="$(free_mb "${dir}")"
    ((free >= need)) ||
      die "Not enough disk space in ${dir}: ${free} MB are free, the update needs ${need} MB. Nothing was changed."
  done
}

file_system() { # the file system that holds PATH or will hold it
  local path="$1"
  while [[ ! -e "${path}" ]]; do path="${path%/*}"; path="${path:-/}"; done
  df -Pk "${path}" | awk 'NR == 2 { print $6 }'
}

# check_memory: both versions run side by side for a while.
check_memory() {
  local available
  [[ -n "${FROM}" ]] || return 0
  available="$(awk '/^(MemAvailable|SwapFree):/ { sum += $2 } END { print int(sum / 1024) }' /proc/meminfo)"
  ((available >= SIDE_BY_SIDE_MEMORY_MB)) ||
    die "Not enough memory: ${available} MB are free, the update needs ${SIDE_BY_SIDE_MEMORY_MB} MB to run the new version beside the old one. Stop other programs or add swap. Nothing was changed."
}

# check_major INSTALLED TARGET: a new major version drops what the last one still
# understood, so every runner has to be on the installed version first, and every worker.
check_major() {
  local out flat i name version behind="" container old
  valid_version "$1" && valid_version "$2" || return 0
  [[ "$(version_major "$1")" -lt "$(version_major "$2")" ]] || return 0
  container="$(serving_container backend)"
  out="$(manage "${container}" runner_versions 2>/dev/null)" && flat="$(json_flat <<<"${out}")" ||
    die "Could not ask the running control plane for the versions of its runners, which ${2%%.*}.0 requires. Nothing was changed."
  for ((i = 0; ; i++)); do
    [[ -n "$(json_get "${flat}" "runners/${i}/id")" ]] || break
    name="$(json_get "${flat}" "runners/${i}/name")"
    version="$(json_get "${flat}" "runners/${i}/version")"
    [[ "${version}" != "${LOCAL_VERSION}" ]] || continue
    [[ "${version}" != null ]] || version=""
    if ! valid_version "${version}" || version_less "${version}" "$1"; then
      behind+="${behind:+, }${name} (${version:-unknown version})"
    fi
  done
  [[ -z "${behind}" ]] ||
    die "OpenCuria $2 needs every runner on $1 first. Update or delete these runners, then try again: ${behind}. Nothing was changed."
  old="$(draining_releases "${FROM}")"
  [[ -n "${old}" ]] || return 0
  info "The worker of ${old//$'\n'/, } is still finishing its runs; OpenCuria $2 waits for it"
  old_workers_ended "${OLD_WORKER_LIMIT}" "${FROM}" ||
    die "OpenCuria $2 needs every run on $1 first, but the worker of ${old//$'\n'/, } is still finishing some. Try again once '$(installer_command) status' no longer lists it. Nothing was changed."
}

# PostgreSQL reads its files only with the major version that wrote them.
check_postgres() {
  local container now new
  container="$(infra_container db)"
  [[ -n "${container}" ]] || return 0
  now="$(inspect "${container}" '{{range .Config.Env}}{{println .}}{{end}}' | sed -n 's/^PG_MAJOR=//p')"
  new="$(docker image inspect --format '{{range .Config.Env}}{{println .}}{{end}}' \
    "$(compose_image "${RELEASE_DIR}/compose.yml" db)" | sed -n 's/^PG_MAJOR=//p')"
  [[ -z "${now}" || -z "${new}" || "${now}" == "${new}" ]] ||
    die "This release ships PostgreSQL ${new}, but the installation runs ${now}. An update never changes PostgreSQL's major version. Nothing was changed."
}

# Redis keeps the password it was created with. A release with another one would start and
# then answer every request with an error.
check_redis_password() {
  local container now
  container="$(infra_container redis)"
  now="$(inspect "${container}" '{{range .Config.Env}}{{println .}}{{end}}' | sed -n 's/^REDISCLI_AUTH=//p')"
  [[ -z "${now}" || "${now}" == "$(env_value "${INSTALL_DIR}/.env" REDIS_PASSWORD)" ]] ||
    die "REDIS_PASSWORD in ${INSTALL_DIR}/.env is not the password that Redis runs with. Put the previous one back. Nothing was changed."
}
