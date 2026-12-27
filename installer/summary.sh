# Sourced by install.sh: the plan before and the summary after an installation or update.
# shellcheck shell=bash

summarize_plan() {
  local active
  active="$(json_file "${ACTIVE_FILE}" release)"
  step "Plan"
  if [[ "${ACTION}" == runner-update ]]; then
    info "Update the runner${FROM:+ from $(release_label "${FROM}")} to ${TARGET_VERSION:-${VERSION}}"
  elif [[ "${ACTION}" == update ]]; then
    if [[ -n "${TARGET_VERSION}" && "${TARGET_VERSION}" == "${active}" ]]; then
      info "OpenCuria ${TARGET_VERSION} is installed: apply the settings in ${INSTALL_DIR}/.env, repair what is missing"
    else
      info "Update${active:+ from $(release_label "${active}")} to ${TARGET_VERSION:-${VERSION}}; configuration and data are kept"
    fi
  fi
  if with_server; then
    if [[ "${SERVER_ENV}" -eq 1 ]]; then
      info "Control plane in ${INSTALL_DIR}: $(env_value "${INSTALL_DIR}/.env" PUBLIC_URL)"
    else
      info "Control plane in ${INSTALL_DIR}: $(public_url_for "${DOMAIN}")"
    fi
    if [[ "${FROM}" == unversioned ]]; then
      info "The first update to a release restarts the web app and API once; later ones do not"
      warn_about_own_files
    fi
    [[ "${SERVER_READY}" -eq 1 ]] || info "Admin: ${ADMIN_EMAIL}"
    if [[ -n "${PREVIEW_DOMAIN}" ]]; then
      info "Web previews on <key>.${PREVIEW_DOMAIN} (DNS *.${PREVIEW_DOMAIN} to this host)"
    elif [[ -n "${PREVIEW_PORTS}" ]]; then
      info "Web previews on ports ${PREVIEW_PORTS} of this host"
    fi
  fi
  if [[ "${WITH_PROXY}" -eq 1 ]]; then
    if [[ "${PROXY_NEW}" -eq 1 ]]; then
      info "Push proxy in ${PUSH_DIR}: https://${PROXY_DOMAIN}, for $(push_platforms) apps ${PUSH_APP_IDS}"
      if proxy_behind_server_caddy; then
        info "The control plane serves the push proxy's domain and sends mobile push through it"
      fi
    else
      info "Push proxy in ${PUSH_DIR}: https://${PROXY_DOMAIN}"
    fi
  fi
  if with_runner; then
    info "Runner in ${INSTALL_DIR}/runner: connects to ${BACKEND_URL}"
  fi
  if [[ "${DATABASE_RESET}" -eq 1 ]]; then
    warn "The database volume ${DB_VOLUME} is missing: a new, empty database is created."
  fi
  if with_runner && [[ "$(runner_release)" == unversioned ]]; then # LEGACY(runner-directory)
    warn "This update restarts the runner once with an interruption: running agent commands end. Later updates keep them."
  elif with_runner && [[ "${RUNNER_FILES}" -eq 1 ]]; then
    info "The runner restarts once its image builds are done; agents, terminals and commands go on"
  fi
  confirm "Continue?" || die "Aborted; nothing was changed."
}

# LEGACY(single-compose-project): Compose files of the admin change services that move
# to a project per release, where nothing of them would apply.
warn_about_own_files() {
  local entry entries=() own=()
  IFS=: read -ra entries <<<"$(env_value "${INSTALL_DIR}/.env" COMPOSE_FILE)"
  # Without COMPOSE_FILE, Compose reads an override by itself.
  [[ "${#entries[@]}" -gt 0 ]] || entries=(compose.override.yml compose.override.yaml
    docker-compose.override.yml docker-compose.override.yaml)
  for entry in "${entries[@]}"; do
    [[ " ${COMPOSE_FILES[*]} " == *" ${entry} "* || ! -f "${INSTALL_DIR}/${entry}" ]] || own+=("${entry}")
  done
  [[ "${#own[@]}" -eq 0 ]] ||
    warn "Your changes in ${own[*]} no longer apply after this update: every release runs from its own files. Settings belong into ${INSTALL_DIR}/.env; for db, redis and gateway you can add a file to COMPOSE_FILE again."
}

print_summary() {
  if [[ "${UPDATE_STATUS}" -ne 0 ]]; then
    printf '\n%s serves; see the warnings above.\n\n' "$(release_label "${JOURNAL[to]}")"
  elif [[ "${ACTION}" == update || "${ACTION}" == runner-update ]]; then
    printf '\n%s%s is installed.%s\n\n' "${C_GREEN}${C_BOLD}" "$(release_label "${JOURNAL[to]}")" "${C_RESET}"
  else
    printf '\n%sOpenCuria is ready.%s\n\n' "${C_GREEN}${C_BOLD}" "${C_RESET}"
  fi
  if with_server; then
    printf '  Web app:   %s\n' "${PUBLIC_URL}"
    if [[ -n "${ADMIN_EMAIL}" ]]; then
      printf '  Admin:     %s\n' "${ADMIN_EMAIL}"
    fi
    if [[ "${PASSWORD_GENERATED}" -eq 1 ]]; then
      printf '  Password:  %s  (generated; store it now, it is not saved)\n' "${ADMIN_PASSWORD}"
    fi
    printf '  Files:     %s\n' "${INSTALL_DIR}"
    printf '  Look at:   docker compose -p %s ps|logs\n' "$(release_project "${JOURNAL[to]}")"
    if [[ -n "${PREVIEW_DOMAIN}" ]]; then
      printf '  Previews:  %s://<key>.%s (owners only)\n' "${PUBLIC_URL%%://*}" "${PREVIEW_DOMAIN}"
    elif [[ -n "${PREVIEW_PORTS}" ]]; then
      printf '  Previews:  ports %s of this host (owners only)\n' "${PREVIEW_PORTS}"
    fi
  fi
  if [[ "${WITH_PROXY}" -eq 1 ]]; then
    printf '  Push proxy: https://%s (docker compose ps|logs in %s)\n' "${PROXY_DOMAIN}" "${PUSH_DIR}"
  fi
  if with_runner; then
    printf '  Runner:    systemctl status %s; journalctl -u %s -f\n' \
      "${RUNNER_SERVICE}" "${RUNNER_SERVICE}"
  fi
  print_next_steps
}

print_next_steps() {
  printf '\nNext steps:\n'
  if [[ "${MODE}" == server && "${ACTION}" != update ]]; then
    printf '  - Add a runner: Settings > Runners > Register Runner shows the command\n'
    printf '    to run on a Linux host with KVM.\n'
  fi
  if with_server && [[ "${PUBLIC_URL}" == https://* ]]; then
    printf '  - HTTPS needs DNS for %s pointing here and ports 80/443 reachable.\n' \
      "${PUBLIC_URL#https://}"
  fi
  if with_server && [[ -n "${PREVIEW_DOMAIN}" ]]; then
    printf '  - Previews need the DNS record *.%s pointing here; each preview gets\n' \
      "${PREVIEW_DOMAIN}"
    printf '    a certificate of its own.\n'
  elif with_server && [[ -n "${PREVIEW_PORTS}" ]]; then
    printf '  - Previews need ports %s reachable from your browsers.\n' "${PREVIEW_PORTS}"
  fi
  if [[ "${PROXY_NEW}" -eq 1 ]]; then
    printf '  - The push proxy needs DNS for %s pointing here and ports 80/443 reachable.\n' \
      "${PROXY_DOMAIN}"
    printf '  - Apps use it when built with PUSH_PROXY_URL=https://%s (push-proxy/README.md);\n' \
      "${PROXY_DOMAIN}"
    printf '    other servers send through it with that value in their .env.\n'
    if proxy_colocated && ! server_caddy; then
      printf '  - Your reverse proxy must forward https://%s to 127.0.0.1:8090.\n' "${PROXY_DOMAIN}"
    fi
  fi
  if [[ "${ACTION}" != *update && "${MODE}" != proxy ]]; then
    printf '  - Build an image under Settings > Image Definitions and connect a model\n'
    printf '    provider under Settings > Provider & Models; the home screen guides you.\n'
  fi
  printf '  - Update it: %s update\n' "$(installer_command)"
  printf '    With status it shows versions and backups, with uninstall it removes everything.\n'
}
