# Sourced by install.sh: "opencuria status". Reads only, also while an update runs.
# shellcheck shell=bash

show_status() {
  detect_files
  detect_docker
  detect_libvirt
  show_release
  show_installation
  if runner_installed; then show_runner; fi
  show_update
  if [[ "${DOCKER_STATE}" == up ]] && server_installed; then show_releases; fi
  show_backups
}

show_release() {
  local flat version previous
  if [[ ! -f "${ACTIVE_FILE}" ]]; then
    info "Version        from before releases (${INSTALLED_TAG:-unknown}); the next update moves to them"
    return 0
  fi
  flat="$(json_flat <"${ACTIVE_FILE}")"
  version="$(json_get "${flat}" release)"
  previous="$(json_get "${flat}" previous)"
  info "Version        $(release_label "${version}"), channel $(json_get "${flat}" channel), since $(json_get "${flat}" at)"
  [[ -z "${previous}" || "${previous}" == unversioned ]] || info "Before         $(release_label "${previous}")"
  if [[ "$(json_get "${flat}" infra_pending)" == true ]]; then
    info "Pending        newer PostgreSQL or Redis: the next update tries again when no run is active"
  fi
}

# The version of the runner, what it says about itself, and its last update.
show_runner() {
  local text flat target reason file
  text="$(release_label "$(runner_release)")"
  if read_runner_status; then
    if runner_connected; then text+=", connected"; else text+=", not connected"; fi
    [[ "$(json_get "${RUNNER_STATUS}" builds)" != [1-9]* ]] ||
      text+=", $(json_get "${RUNNER_STATUS}" builds) running image builds or captures"
  fi
  info "Runner runs    ${text}"
  file="$(runner_control)/update.json"
  [[ -f "${file}" ]] && flat="$(json_flat <"${file}")" || return 0
  target="$(release_label "$(json_get "${flat}" target)")"
  reason="$(json_get "${flat}" reason)"
  case "$(json_get "${flat}" state)" in
    done) text="complete" ;;
    failed) text="failed: ${reason}" ;;
    waiting) text="waits for image builds to finish" ;;
    *) text="under way" ;;
  esac
  info "Runner update  to ${target} at $(json_get "${flat}" at): ${text}"
}

show_update() {
  local flat result pid=0 what since
  if read_journal; then
    MODE="${JOURNAL[mode]}" # for before_switch
    read -r pid what since <"${UPDATE_DIR}/lock" || true
    if [[ "${pid}" =~ ^[0-9]+$ && "/proc/${pid}/fd/9" -ef "${UPDATE_DIR}/lock" ]]; then
      info "Update         to $(release_label "${JOURNAL[to]}") running since ${since}: step ${JOURNAL[step]} (process ${pid}, ${what})"
    elif before_switch; then
      info "Update         to $(release_label "${JOURNAL[to]}") was interrupted in step ${JOURNAL[step]}; the next run of the installer takes it back"
    else
      info "Update         to $(release_label "${JOURNAL[to]}") was interrupted in step ${JOURNAL[step]}; the next run of the installer completes it"
    fi
    info "               log: ${JOURNAL[log]}"
  fi
  [[ -f "${RESULT_FILE}" ]] || return 0
  flat="$(json_flat <"${RESULT_FILE}")" || return 0
  case "$(json_get "${flat}" result)" in
    done) result="complete" ;;
    rolled-back) result="failed and taken back: $(json_get "${flat}" reason)" ;;
    *) result="not complete: $(json_get "${flat}" reason)" ;;
  esac
  info "Last run       to $(release_label "$(json_get "${flat}" to)") at $(json_get "${flat}" at): ${result}"
  info "               log: $(json_get "${flat}" log)"
}

# One line per release with containers, and what its worker does.
show_releases() {
  local project id active states line running backend
  active="$(serving_release)"
  [[ -n "${active}" && "${active}" != unversioned ]] || return 0
  backend="$(release_container "${active}" backend)"
  states=""
  if container_running "${backend}"; then states="$(worker_states "${backend}")" || states=""; fi
  for project in $(release_projects); do
    id="$(project_release "${project}")"
    running="$(docker container ls -q --filter "label=com.docker.compose.project=${project}" | grep -c . || true)"
    [[ "${running}" -gt 0 || "${id}" == "${active}" ]] || continue
    line="$(sed -n "s/^${id} \([a-z]*\) \([0-9]*\)\$/worker \1, \2 active runs/p" <<<"${states}" | head -n 1)"
    if [[ "${id}" == "${active}" ]]; then
      info "Serving        $(release_label "${id}"): $(plural "${running}" "running container")${line:+, ${line}}"
    else
      info "Finishing      $(release_label "${id}"): $(plural "${running}" "running container")${line:+, ${line}}"
    fi
  done
}

show_backups() {
  local files=() file db container
  mapfile -t files < <({ find "${BACKUP_DIR}" -maxdepth 1 -name '*.dump' 2>/dev/null || true; } | sort -r)
  [[ "${#files[@]}" -gt 0 ]] || return 0
  info "Backups        of the database before each update, <time>-<from>-<to>.dump in ${BACKUP_DIR}:"
  for file in "${files[@]}"; do info "                 ${file##*/} ($(du -h "${file}" | cut -f1))"; done
  container="$(infra_container db 2>/dev/null)" || true
  container="$(inspect "${container:-none}" '{{.Name}}')"
  container="${container#/}"
  container="${container:-opencuria_db}" db="$(db_name)"
  cat >&3 <<EOF

    An update never needs a backup: when it fails, the old version goes on. To put a
    backup back after an accident (everything since then is lost):
      docker stop \$(docker ps -q --filter label=opencuria.release)
      docker exec ${container} dropdb -U $(db_user) --force ${db}
      docker exec ${container} createdb -U $(db_user) ${db}
      docker exec -i ${container} pg_restore -U $(db_user) -d ${db} --exit-on-error \\
        < ${files[0]}
      $(installer_command) update
    The last command migrates the data to the installed version and starts it.
EOF
}
