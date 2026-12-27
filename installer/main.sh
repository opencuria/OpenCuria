# Sourced by install.sh: what the installer of a release does with an action.
# shellcheck shell=bash

installer_main() {
  local tag
  read_options "${OPTIONS[@]}"
  # Before it reads anything: until then the running installer changes all of it.
  if [[ "${GUARD}" -eq 1 ]]; then wait_for_installer; fi
  load_context
  TARGET_VERSION="$(json_file "${RELEASE_DIR}/release.json" version)"
  if [[ "${ACTION}" == runner-update ]]; then begin_runner_update; fi
  load_mirrors
  INSTALLED_TAG="$(installed_tag)"
  tag="${INSTALLED_TAG}"
  if [[ "${VERSION_SET}" -eq 0 && -n "${tag}" ]]; then VERSION="${tag}"; fi
  case "${ACTION}" in
    resume)
      resume_update
      [[ "${GUARD}" -eq 1 ]] || exit "${UPDATE_STATUS}"
      if [[ -f "${JOURNAL_FILE}" ]] && needs_docker && ! docker_ready; then start_over; fi
      exit 0 # another try would end the same way
      ;;
    status)
      show_status
      return 0
      ;;
  esac
  CURRENT_STEP="Detecting the installation"
  recover_runner
  detect_files
  detect_docker
  detect_libvirt
  choose_action
  if [[ "${ACTION}" == uninstall ]]; then
    uninstall
    return 0
  fi
  plan_installation
  claim_installation
  run_update
  if [[ "${UPDATE_STATUS}" -eq 0 || "${UPDATE_STATUS}" -eq "${EXIT_INCOMPLETE}" ]]; then
    PUBLIC_URL="$(env_value "${INSTALL_DIR}/.env" PUBLIC_URL)"
    print_summary 2>/dev/null || true # nobody has to read it
  fi
  if [[ "${UPDATE_STATUS}" -eq 0 && -n "${OPENCURIA_NEXT_HOP:-}" ]]; then continue_to_target "${JOURNAL[to]}"; fi
  exit "${UPDATE_STATUS}"
}

# plan_installation: what this run installs or updates, with every question answered
# before anything changes.
plan_installation() {
  case "${ACTION}" in
    full | server | runner | proxy) MODE="${ACTION}" ;;
    runner-update)
      runner_installed || die "This host runs no runner (${INSTALL_DIR}); nothing to update."
      MODE=runner
      ;;
    update)
      if server_installed && runner_installed; then
        MODE=full
      elif server_installed; then
        MODE=server
      elif runner_installed; then
        MODE=runner
      elif proxy_installed; then
        MODE=proxy
      else
        die "OpenCuria is not installed on this host (${INSTALL_DIR}); nothing to update. Install it with: curl -fsSL ${INSTALL_URL} | sudo bash"
      fi
      ;;
  esac
  # The control plane's gateway serves a push proxy next to it: both change together.
  if [[ "${MODE}" == proxy ]] && server_installed; then
    if runner_installed; then MODE=full; else MODE=server; fi
    info "The control plane on this host serves the push proxy; updating it as well."
  fi
  # A runner may be older than its control plane, never newer.
  if [[ "${ACTION}" != runner-update && "${MODE}" == runner ]] && server_installed; then
    MODE=full
    info "The control plane on this host gets the same version; updating it as well."
  fi
  # An installed push proxy is always updated along.
  if [[ "${PROXY}" -eq 1 || "${MODE}" == proxy ]] ||
    { [[ "${ACTION}" != runner-update ]] && proxy_installed; }; then WITH_PROXY=1; fi
  if [[ "${WITH_PROXY}" -eq 1 && "${MODE}" == runner ]] && ! proxy_installed; then
    die "This host runs a runner only; --proxy adds the push proxy to a control plane. Install it on its own with the proxy action."
  fi

  if with_runner; then check_runner_host; fi
  # Volumes and containers are only visible while Docker runs.
  if [[ "${DOCKER_STATE}" == down ]] && needs_docker; then
    start_docker 1
    detect_docker
  fi
  if with_server; then
    collect_server_settings
    collect_preview_settings
    FROM="$(serving_release)"
  elif [[ "${PREVIEW_SET}" -eq 1 ]]; then
    die "Web previews belong to the control plane; this host runs none."
  elif with_runner; then
    FROM="$(runner_release)"
  else
    FROM="$(json_file "${ACTIVE_FILE}" release)"
  fi
  if [[ "${WITH_PROXY}" -eq 1 ]]; then collect_proxy_settings; fi
  if with_server || { [[ "${WITH_PROXY}" -eq 1 ]] && ! proxy_colocated; }; then
    check_ports_free
  fi
  if with_runner; then collect_runner_settings; fi
  if [[ "${MODE}" == runner ]]; then check_backend_reachable; fi
  if with_runner; then plan_runner_version; fi
  summarize_plan
  if needs_docker; then ensure_docker; fi
}

# plan_runner_version: a runner may be older than its control plane, never newer. The one
# next to a control plane gets the version that this run installs there.
plan_runner_version() {
  local installed
  installed="$(runner_release)"
  if [[ "${MODE}" == runner ]] && valid_version "${installed}" && version_less "${TARGET_VERSION}" "${installed}"; then
    die "OpenCuria ${installed} is installed, newer than ${TARGET_VERSION}. Downgrades are not supported; nothing was changed."
  fi
  [[ "${MODE}" == runner ]] || ! loopback_url "${BACKEND_URL}" || return 0
  check_runner_target "${TARGET_VERSION}" || die "Cannot reach the control plane at ${BACKEND_URL} from this host."
  [[ -n "${RUNNER_TOO_NEW}" ]] || return 0
  if [[ "${MODE}" == runner ]]; then
    die "A runner is never newer than its control plane: ${RUNNER_TOO_NEW}, this is ${TARGET_VERSION}. Update the control plane first. Nothing was changed."
  fi
  warn "The runner on this host keeps its version: ${RUNNER_TOO_NEW}, and a runner is never newer."
  MODE=server
}

# claim_installation: a new installation has no lock until now.
claim_installation() {
  local before="${SERVER_ENV}${RUNNER_ENV}${PROXY_ENV}"
  take_lock "${ACTION}"
  # A new database has no account yet, whatever the files say.
  [[ "${DATABASE_RESET}" -eq 0 ]] || rm -f "${INSTALL_DIR}/.bootstrapped"
  detect_files
  [[ "${before}" == "${SERVER_ENV}${RUNNER_ENV}${PROXY_ENV}" && ! -f "${JOURNAL_FILE}" ]] ||
    die "Another installer changed this host in the meantime. Run the installer again."
}

# continue_to_target RELEASE: this one, which is installed now, was a stop on the way to
# the one asked for.
continue_to_target() {
  local action=update args
  [[ "${ACTION}" != runner-update ]] || action=runner-update
  args=("${action}" --yes --dir "${INSTALL_DIR}")
  [[ "${VERSION_SET}" -eq 0 ]] || args+=(--version "${VERSION}")
  info "Going on to the next release"
  unset OPENCURIA_NEXT_HOP
  trap - INT TERM HUP PIPE # what is ignored stays ignored across exec
  cleanup
  exec bash "${RELEASES_DIR}/$1/install.sh" "${args[@]}"
}
