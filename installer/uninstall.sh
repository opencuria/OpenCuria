# Sourced by install.sh: removes OpenCuria from this host.
# shellcheck shell=bash

# Storage that runner/.env moved out of the default directories.
custom_runner_paths() {
  local env_file="${INSTALL_DIR}/runner/.env" file key path
  if [[ ! -f "${env_file}" ]]; then
    for file in "${RUNNERS_DIR}"/*/.env; do env_file="${file}"; done
  fi
  for key in "${RUNNER_PATH_KEYS[@]}"; do
    path="$(env_value "${env_file}" "${key}")"
    [[ -n "${path}" && "${path}" != "${DATA_DIR}" && "${path}" != "${DATA_DIR}"/* &&
      "${path}" != "${STATE_DIR}" && "${path}" != "${ROOT_SHARE_DIR}"/* ]] || continue
    printf '%s\n' "${path}"
  done
}

# Only paths that clearly belong to OpenCuria are deleted.
removable_path() {
  [[ "$1" =~ ^/[A-Za-z0-9._-]+/[A-Za-z0-9._/-]+$ && "$1" != *..* && "${1,,}" == *opencuria* ]]
}

uninstall_plan() {
  local paths=() path entry
  step "Plan: uninstall OpenCuria"
  if runner_installed; then info "Runner service ${RUNNER_SERVICE}"; fi
  if [[ "${#VM_DOMAINS[@]}" -gt 0 || "${#VM_NETWORKS[@]}" -gt 0 ]]; then
    info "Workspaces: $(plural "${#VM_DOMAINS[@]}" VM) (${VM_RUNNING} running) and $(plural "${#VM_NETWORKS[@]}" network)"
  fi
  if [[ "${#CP_CONTAINERS[@]}" -gt 0 || "${#CP_VOLUMES[@]}" -gt 0 ]]; then
    info "Control plane: $(plural "${#CP_CONTAINERS[@]}" container), $(plural "${#CP_VOLUMES[@]}" volume) (database, files, certificates)"
  fi
  if [[ "${#PUSH_CONTAINERS[@]}" -gt 0 || "${#PUSH_VOLUMES[@]}" -gt 0 ]]; then
    info "Push proxy: $(plural "${#PUSH_CONTAINERS[@]}" container), $(plural "${#PUSH_VOLUMES[@]}" volume)"
  fi
  if [[ "${#CP_IMAGES[@]}" -gt 0 ]]; then
    info "Docker images: $(plural "${#CP_IMAGES[@]}" image) of OpenCuria"
  fi
  for entry in "${INSTALL_ENTRIES[@]}"; do
    if [[ -e "${INSTALL_DIR}/${entry}" ]]; then
      paths+=("${INSTALL_DIR}")
      break
    fi
  done
  paths+=("${LEFTOVER_PATHS[@]}")
  while IFS= read -r path; do
    [[ -n "${path}" && -e "${path}" ]] || continue
    if removable_path "${path}"; then paths+=("${path}"); fi
  done < <(custom_runner_paths)
  if [[ -e "${RUNNER_UNIT}" || -L "${RUNNER_UNIT}" ]]; then paths+=("${RUNNER_UNIT}"); fi
  if command_is_ours; then paths+=("${COMMAND}"); fi
  [[ "${#paths[@]}" -eq 0 ]] || info "Files: ${paths[*]}"
  if [[ "${DOCKER_STATE}" == down ]]; then
    info "Not checked: Docker containers (Docker is not running)"
  fi
  if [[ "${LIBVIRT_STATE}" == down ]]; then
    info "Not checked: workspace VMs (libvirt is not running)"
  fi
  info "Kept: system packages such as Docker, QEMU and libvirt"
  warn "This permanently deletes all workspaces, chats, users and settings on this host."
}

confirm_uninstall() {
  local answer=""
  [[ "${ASSUME_YES}" -eq 0 ]] || return 0
  [[ "${TTY}" -eq 1 ]] ||
    die "Uninstalling deletes all data; without a terminal, confirm with --yes."
  ask answer 'Type "uninstall" to delete everything'
  [[ "${answer}" == uninstall ]] || die "Aborted; nothing was changed."
}

stop_runner() {
  step "Stopping the runner"
  if has_systemd; then
    systemctl stop "${RUNNER_SERVICE}.service" >/dev/null 2>&1 || true
    systemctl disable "${RUNNER_SERVICE}.service" >/dev/null 2>&1 || true
    if systemctl is-active --quiet "${RUNNER_SERVICE}.service"; then
      die "Could not stop ${RUNNER_SERVICE}. Check: systemctl status ${RUNNER_SERVICE}"
    fi
  fi
  # Runners started by hand from the installation directory.
  local pattern="${INSTALL_DIR}/runner(s/[^/ ]+)?/\\.venv/bin/python" deadline=$(($(uptime_s) + 20))
  pgrep -f "${pattern}" >/dev/null || return 0
  pkill -TERM -f "${pattern}" || true
  while pgrep -f "${pattern}" >/dev/null; do
    if (($(uptime_s) >= deadline)); then
      pkill -KILL -f "${pattern}" || true
      sleep 1
      if pgrep -f "${pattern}" >/dev/null; then
        die "Could not stop the runner processes: $(pgrep -af "${pattern}" | head -n 3)"
      fi
      break
    fi
    sleep 1
  done
}

# The control plane and the push proxy: containers first, they use the networks.
remove_control_plane() {
  [[ "${DOCKER_STATE}" == up ]] || return 0
  local containers=("${CP_CONTAINERS[@]}" "${PUSH_CONTAINERS[@]}")
  local volumes=("${CP_VOLUMES[@]}" "${PUSH_VOLUMES[@]}")
  local networks=("${PUSH_NETWORKS[@]}" "${CP_NETWORKS[@]}")
  [[ "${#containers[@]}" -gt 0 || "${#volumes[@]}" -gt 0 ||
    "${#networks[@]}" -gt 0 || "${#CP_IMAGES[@]}" -gt 0 ]] || return 0
  if [[ "${#PUSH_CONTAINERS[@]}" -eq 0 && "${#PUSH_VOLUMES[@]}" -eq 0 ]]; then
    step "Removing the control plane"
  elif [[ "${#CP_CONTAINERS[@]}" -eq 0 && "${#CP_VOLUMES[@]}" -eq 0 ]]; then
    step "Removing the push proxy"
  else
    step "Removing the control plane and the push proxy"
  fi
  local out images=() image
  # shellcheck disable=SC2046 # names without spaces
  forget_lost_containers "${COMPOSE_PROJECT}" "${PUSH_PROJECT}" $(release_projects) || true
  if [[ "${#containers[@]}" -gt 0 ]]; then
    out="$(docker container inspect --format '{{.Config.Image}}' "${containers[@]}" 2>/dev/null)" ||
      out=""
    lines_to images "${out}"
    out="$(docker container rm -f "${containers[@]}" 2>&1)" ||
      die "Could not remove the containers: ${out}"
  fi
  if [[ "${#volumes[@]}" -gt 0 ]]; then
    out="$(docker volume rm -f "${volumes[@]}" 2>&1)" ||
      die "Could not remove the volumes: ${out}"
  fi
  if [[ "${#networks[@]}" -gt 0 ]]; then
    out="$(docker network rm "${networks[@]}" 2>&1)" ||
      die "Could not remove the networks: ${out}"
  fi
  # OpenCuria images in every version; third-party images unless something else uses them.
  if [[ "${#CP_IMAGES[@]}" -gt 0 ]]; then
    out="$(docker image rm -f "${CP_IMAGES[@]}" 2>&1)" ||
      warn "Kept OpenCuria images that other containers use: ${out}"
  fi
  for image in "${images[@]}"; do
    [[ "${image}" != ghcr.io/opencuria/* && "${image}" != "${SOURCE_IMAGES}"/* ]] || continue
    docker image rm "${image}" >/dev/null 2>&1 || info "Kept image ${image} (in use)"
  done

  detect_docker
  [[ "${DOCKER_STATE}" == up ]] || die "Docker stopped responding while removing the control plane."
  [[ "${#CP_CONTAINERS[@]}" -eq 0 && "${#CP_VOLUMES[@]}" -eq 0 &&
    "${#PUSH_CONTAINERS[@]}" -eq 0 && "${#PUSH_VOLUMES[@]}" -eq 0 ]] ||
    die "Still present after removal: ${CP_CONTAINERS[*]-} ${CP_VOLUMES[*]-} ${PUSH_CONTAINERS[*]-} ${PUSH_VOLUMES[*]-}"
  info "Removed"
}

remove_domain() {
  local name="$1" state out
  state="$(virsh_ domstate "${name}" 2>/dev/null)" || return 0 # already gone
  state="${state%%$'\n'*}"
  if [[ "${state}" != "shut off" ]]; then
    out="$(virsh_ destroy "${name}" 2>&1)" || {
      state="$(virsh_ domstate "${name}" 2>/dev/null)" || return 0
      [[ "${state%%$'\n'*}" == "shut off" ]] ||
        die "Could not stop the workspace VM ${name}: ${out}"
    }
  fi
  # A transient domain is gone once it is stopped.
  virsh_ dominfo "${name}" >/dev/null 2>&1 || return 0
  out="$(virsh_ undefine "${name}" --managed-save --snapshots-metadata \
    --checkpoints-metadata --nvram 2>&1)" ||
    out="$(virsh_ undefine "${name}" --nvram 2>&1)" ||
    out="$(virsh_ undefine "${name}" 2>&1)" ||
    die "Could not remove the workspace VM ${name}: ${out}"
}

remove_network() {
  local name="$1" out
  virsh_ net-info "${name}" >/dev/null 2>&1 || return 0
  virsh_ net-destroy "${name}" >/dev/null 2>&1 || true # fails when already inactive
  virsh_ net-info "${name}" >/dev/null 2>&1 || return 0 # transient: gone
  out="$(virsh_ net-undefine "${name}" 2>&1)" ||
    die "Could not remove the workspace network ${name}: ${out}"
}

remove_workspaces() {
  [[ "${LIBVIRT_STATE}" == up ]] || return 0
  [[ "${#VM_DOMAINS[@]}" -gt 0 || "${#VM_NETWORKS[@]}" -gt 0 ]] || return 0
  step "Removing workspace VMs"
  local name
  for name in "${VM_DOMAINS[@]}"; do remove_domain "${name}"; done
  for name in "${VM_NETWORKS[@]}"; do remove_network "${name}"; done
  detect_libvirt
  [[ "${LIBVIRT_STATE}" == up ]] || die "libvirt stopped responding while removing workspace VMs."
  [[ "${#VM_DOMAINS[@]}" -eq 0 && "${#VM_NETWORKS[@]}" -eq 0 ]] ||
    die "Still present after removal: ${VM_DOMAINS[*]-} ${VM_NETWORKS[*]-}"
  info "Removed"
}

# remove_guest_rules: what a runner sets up on its host for the workspaces: the filter of
# their network cards (network_filter.py) and the guard of the host (host_input_guard.py).
remove_guest_rules() {
  local filter=opencuria-workspace table=opencuria_guest_input
  if [[ "${LIBVIRT_STATE}" == up ]] && virsh_ nwfilter-dumpxml "${filter}" >/dev/null 2>&1; then
    virsh_ nwfilter-undefine "${filter}" >/dev/null ||
      warn "Kept the network filter ${filter}. Remove it with: virsh nwfilter-undefine ${filter}"
  fi
  if command -v nft >/dev/null && nft list table inet "${table}" >/dev/null 2>&1; then
    nft delete table inet "${table}" ||
      warn "Kept the firewall table ${table}; it is gone after the next start of this host."
  fi
}

remove_files() {
  step "Removing files"
  local path entry kept
  # Custom storage first: the paths come from runner/.env.
  while IFS= read -r path; do
    [[ -n "${path}" && ( -e "${path}" || -L "${path}" ) ]] || continue
    if removable_path "${path}"; then
      rm -rf -- "${path}"
      [[ ! -f "${path}.pub" ]] || rm -f -- "${path}.pub"
    else
      warn "Kept ${path} (set in runner/.env); delete it yourself if it only holds OpenCuria data."
    fi
  done < <(custom_runner_paths)
  for path in "${LEFTOVER_PATHS[@]}"; do rm -rf -- "${path}"; done

  rm -f -- "${RUNNER_UNIT}".new.[0-9]* # of an interrupted update
  if [[ -e "${RUNNER_UNIT}" || -L "${RUNNER_UNIT}" || -d "${RUNNER_UNIT}.d" ]]; then
    rm -rf -- "${RUNNER_UNIT}" "${RUNNER_UNIT}.d"
    if has_systemd; then
      systemctl daemon-reload || warn "systemctl daemon-reload failed."
      systemctl reset-failed "${RUNNER_SERVICE}.service" >/dev/null 2>&1 || true
    fi
  fi

  if command_is_ours; then rm -f "${COMMAND}"; fi
  rm -f "${COMMAND}.next" # of an interrupted update
  for entry in "${INSTALL_ENTRIES[@]}"; do rm -rf -- "${INSTALL_DIR:?}/${entry}"; done
  if [[ -d "${INSTALL_DIR}" ]] && ! rmdir "${INSTALL_DIR}" 2>/dev/null; then
    kept="$(find "${INSTALL_DIR}" -mindepth 1 -maxdepth 1 -printf '%f ' | head -c 200)" || true
    info "Kept ${INSTALL_DIR}: it holds other files (${kept% })"
  fi

  # The pin only keeps libvirt working next to Docker.
  if ! command -v docker >/dev/null; then unpin_libvirt_firewall_backend; fi
  info "Removed"
}

verify_uninstalled() {
  local left=()
  detect_files
  [[ "${DOCKER_STATE}" != up ]] || detect_docker
  [[ "${LIBVIRT_STATE}" != up ]] || detect_libvirt
  if server_installed; then left+=("control plane"); fi
  if proxy_installed; then left+=("push proxy"); fi
  if runner_installed; then left+=("runner"); fi
  if has_leftovers; then left+=("workspace VMs or runner data"); fi
  [[ "${#left[@]}" -eq 0 ]] ||
    die "Uninstall incomplete; still present: ${left[*]}. Run the uninstaller again."
}

# An interrupted update must not come back at the next boot.
forget_update() {
  if has_systemd; then remove_resume_unit; else rm -f "${RESUME_UNIT}"; fi
  rm -f "${JOURNAL_FILE}"
}

uninstall() {
  # Docker and libvirt must run to see and remove containers and VMs. Start
  # them only where traces of OpenCuria point to something to remove.
  if [[ "${DOCKER_STATE}" == down ]] && { server_installed || proxy_installed; }; then
    start_docker 0
    detect_docker
  fi
  if [[ "${LIBVIRT_STATE}" == down ]] && { runner_installed || has_leftovers; }; then
    start_libvirt
    detect_libvirt
  fi
  if ! server_installed && ! runner_installed && ! proxy_installed && ! has_leftovers &&
    [[ "${#CP_IMAGES[@]}" -eq 0 ]]; then
    info "OpenCuria is not installed on this host (${INSTALL_DIR}); nothing to remove."
    return 0
  fi

  uninstall_plan
  confirm_uninstall
  local runner_only=0
  if runner_installed && ! server_installed; then runner_only=1; fi
  forget_update
  stop_runner
  remove_control_plane
  remove_workspaces
  remove_guest_rules
  remove_files
  verify_uninstalled

  printf '\n%sOpenCuria has been removed from this host.%s\n' "${C_GREEN}${C_BOLD}" "${C_RESET}"
  if [[ "${runner_only}" -eq 1 ]]; then
    printf '  - The control plane still lists this runner: delete it under Settings > Runners.\n'
  fi
  printf '  - Docker, QEMU and libvirt stay installed; remove them with apt if unused.\n'
}
