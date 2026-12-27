# Sourced by install.sh: the action and the settings of the control plane and the
# runner, asked on the terminal or taken from the options and the installation.
# shellcheck shell=bash

# -- action ----------------------------------------------------------------------

containers_status() { # containers_status RUNNING TOTAL
  case "${DOCKER_STATE}" in
    missing) printf 'Docker is not installed' ;;
    down) printf 'Docker is not running' ;;
    up)
      if [[ "$2" -eq 0 ]]; then
        printf 'no containers'
      else
        printf '%s of %s running' "$1" "$(plural "$2" container)"
      fi
      ;;
  esac
}

runner_status() {
  local state
  has_systemd || { printf 'no systemd'; return 0; }
  if [[ ! -e "${RUNNER_UNIT}" ]]; then
    printf 'service missing'
    return 0
  fi
  state="$(systemctl is-active "${RUNNER_SERVICE}.service" 2>/dev/null)" || true
  printf 'service %s' "${state:-unknown}"
}

show_installation() {
  local url
  say "" "" ""
  say "" "OpenCuria is installed on this host:" ""
  if server_installed; then
    url="$(env_value "${INSTALL_DIR}/.env" PUBLIC_URL)"
    info "Control plane  ${url:-${INSTALL_DIR}} ($(containers_status "${CP_RUNNING}" "${CP_CURRENT}"))"
  fi
  if proxy_installed; then
    url="$(env_value "${PUSH_DIR}/.env" PUSH_PROXY_DOMAIN)"
    url="${url:+https://${url}}"
    info "Push proxy     ${url:-${PUSH_DIR}} ($(containers_status "${PUSH_RUNNING}" "${#PUSH_CONTAINERS[@]}"))"
  fi
  if runner_installed; then
    url="$(env_value "${INSTALL_DIR}/runner/.env" RUNNER_BACKEND_URL)"
    info "Runner         ${INSTALL_DIR}/runner ($(runner_status)${url:+, control plane ${url}})"
  fi
  case "${LIBVIRT_STATE}" in
    up)
      if [[ "${#VM_DOMAINS[@]}" -gt 0 ]]; then
        info "Workspaces     $(plural "${#VM_DOMAINS[@]}" VM), ${VM_RUNNING} running"
      fi
      ;;
    down) runner_installed && info "Workspaces     unknown: libvirt is not running" ;;
  esac
  return 0
}

# How the menu calls what an update installs.
target_name() {
  if [[ -n "${TARGET_VERSION}" ]]; then
    if [[ "${TARGET_VERSION}" == "$(json_file "${ACTIVE_FILE}" version)" ]]; then
      printf 'version %s again (applies a changed .env, repairs)' "${TARGET_VERSION}"
    else
      printf 'version %s' "${TARGET_VERSION}"
    fi
  else
    case "${VERSION}" in
      latest) printf 'the latest version' ;;
      dev) printf 'the latest dev build' ;;
      *) printf 'version %s' "${VERSION}" ;;
    esac
  fi
}

choose_action() {
  local choice
  if [[ -n "${ACTION}" ]]; then
    return 0
  fi
  if server_installed || runner_installed || proxy_installed; then
    if [[ "${TTY}" -eq 0 ]]; then
      ACTION=update
      info "OpenCuria is installed; updating it (pass uninstall to remove it)."
      return 0
    fi
    show_installation
    local target
    target="$(target_name)"
    if [[ "${PROXY}" -eq 1 ]] && server_installed && ! proxy_installed; then
      target+=" and add the push proxy"
    fi
    cat >/dev/tty <<EOF

What do you want to do?
  1) Update to ${target}, keeping configuration and data
  2) Uninstall OpenCuria completely, including all workspaces and data

EOF
    ask choice "Choice" 1
    case "${choice}" in
      1) ACTION=update ;;
      2) ACTION=uninstall ;;
      *) die "Invalid choice: ${choice}" ;;
    esac
    return 0
  fi

  [[ "${TTY}" -eq 1 ]] || die "No terminal to ask on: pass an action (full, server or runner)."
  if has_leftovers; then
    warn "Found remains of an earlier installation (workspace VMs or runner data). To remove them first: $(installer_command) uninstall"
  fi
  if [[ "${PROXY}" -eq 1 ]]; then
    cat >/dev/tty <<'EOF'

What should this host run?
  1) Everything: control plane, push proxy and a runner, wired together
  2) Control plane and push proxy: backend, web app, database, HTTPS proxy, push proxy
  3) Runner only: connect this host to an existing control plane
  4) Push proxy only: relay mobile push for OpenCuria servers

EOF
  else
    cat >/dev/tty <<'EOF'

What should this host run?
  1) Everything: control plane and a runner, wired together
  2) Control plane only: backend, web app, database and HTTPS proxy
  3) Runner only: connect this host to an existing control plane

EOF
  fi
  ask choice "Choice" 1
  case "${choice}" in
    1) ACTION=full ;;
    2) ACTION=server ;;
    3) ACTION=runner PROXY=0 ;;
    4) [[ "${PROXY}" -eq 1 ]] || die "Invalid choice: ${choice}"; ACTION=proxy ;;
    *) die "Invalid choice: ${choice}" ;;
  esac
}

# -- questions -------------------------------------------------------------------

validate_server_env() {
  local env_file="${INSTALL_DIR}/.env" key
  # Since 29 November 2026 every control plane has one. The database of an older one
  # cannot be migrated either.
  [[ -n "$(env_value "${env_file}" REDIS_PASSWORD)" ]] ||
    die "This control plane is from before 29 November 2026 and cannot be updated: uninstall it ($(installer_command) uninstall) and install fresh."
  require_env "${env_file}" PUBLIC_URL DJANGO_SECRET_KEY DB_PASSWORD CREDENTIAL_ENCRYPTION_KEY
  # What the installer reads itself. Compose would put variables into it.
  for key in COMPOSE_FILE COMPOSE_PROFILES PUBLIC_URL PREVIEW_DOMAIN PREVIEW_PORTS BACKEND_PORT \
    WEBAPP_PORT DB_NAME DB_USER; do
    [[ "$(env_value "${env_file}" "${key}")" != *\$* ]] ||
      die "${key} in ${env_file} contains a variable (\$), which the installer does not resolve. Write the value itself. Nothing was changed."
  done
}

collect_server_settings() {
  if [[ "${SERVER_ENV}" -eq 1 ]]; then
    validate_server_env
    [[ "${DOMAIN_SET}" -eq 0 ]] ||
      warn "--domain is ignored for an existing control plane; PUBLIC_URL in ${INSTALL_DIR}/.env stays."
    # The configuration survived but the database did not: bootstrap again.
    if [[ "${SERVER_READY}" -eq 1 && "${DOCKER_STATE}" != down && "${CP_DATA}" -eq 0 ]]; then
      SERVER_READY=0
      DATABASE_RESET=1
      [[ -n "${ADMIN_EMAIL}" ]] ||
        ADMIN_EMAIL="$(head -n 1 "${INSTALL_DIR}/.bootstrapped" 2>/dev/null || true)"
    fi
  else
    if [[ "${CP_DATA}" -eq 1 ]]; then
      die "Found the control plane database (Docker volume ${DB_VOLUME}) but not ${INSTALL_DIR}/.env, which holds its password and encryption key. Restore .env from your backup, or uninstall OpenCuria to start over."
    fi
    if [[ "${DOMAIN_SET}" -eq 0 ]]; then
      ask DOMAIN "Domain pointing to this host, for HTTPS"
    fi
    DOMAIN="$(bare_domain "${DOMAIN}")"
    if [[ -z "${DOMAIN}" ]]; then
      allow_plain_http "No domain: the control plane would serve plain HTTP on $(detect_ip)"
      DOMAIN="$(detect_ip)"
    fi
    [[ "${DOMAIN}" =~ ^[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?$ ]] ||
      die "Invalid domain: ${DOMAIN}"
    if [[ "$(public_url_for "${DOMAIN}")" == http://* ]]; then
      allow_plain_http "${DOMAIN} gets no HTTPS certificate: the control plane would serve plain HTTP"
    fi
  fi

  if [[ "${SERVER_READY}" -eq 0 ]]; then
    if [[ -z "${ADMIN_EMAIL}" || "${DATABASE_RESET}" -eq 1 ]]; then
      ask ADMIN_EMAIL "Admin email" "${ADMIN_EMAIL}"
    fi
    [[ "${ADMIN_EMAIL}" =~ ^[^[:space:]@]+@[^[:space:]@]+$ ]] ||
      die "A valid admin email is required (--admin-email)."
    if [[ -z "${ADMIN_PASSWORD}" ]]; then
      ask_secret ADMIN_PASSWORD "Admin password (empty: generate one)"
    fi
    if [[ -z "${ADMIN_PASSWORD}" ]]; then
      ADMIN_PASSWORD="$(random_string 20)"
      PASSWORD_GENERATED=1
    fi
    [[ "${#ADMIN_PASSWORD}" -ge 8 ]] || die "The admin password needs at least 8 characters."
  fi
}

# The control plane's URL: configured, or the one this run installs.
server_public_url() {
  if [[ "${SERVER_ENV}" -eq 1 ]]; then
    env_value "${INSTALL_DIR}/.env" PUBLIC_URL
  else
    public_url_for "${DOMAIN}"
  fi
}

# Web previews (PREVIEW_DOMAIN or PREVIEW_PORTS in .env, compose.release.yml passes
# them on): new control planes ask, updates keep the configured mode unless an option
# changes it.
collect_preview_settings() {
  local env_file="${INSTALL_DIR}/.env" answer url host first last
  if [[ "${PREVIEW_SET}" -eq 0 ]]; then
    if [[ "${SERVER_ENV}" -eq 1 ]]; then
      PREVIEW_DOMAIN="$(env_value "${env_file}" PREVIEW_DOMAIN)"
      PREVIEW_PORTS="$(env_value "${env_file}" PREVIEW_PORTS)"
    elif [[ "${TTY}" -eq 1 ]]; then
      ask answer "Web previews of workspace apps: a domain NAME (DNS *.NAME to this host), ports such as 8100-8199, or empty for none"
      if [[ "${answer}" =~ ^[0-9]+(-[0-9]+)?$ ]]; then
        PREVIEW_PORTS="${answer}"
      else
        PREVIEW_DOMAIN="$(bare_domain "${answer}")"
      fi
    fi
  fi
  url="$(server_public_url)"
  host="${url#*://}"
  host="${host%%/*}"
  host="${host%%:*}"
  if [[ -n "${PREVIEW_PORTS}" ]]; then
    [[ "${PREVIEW_PORTS}" =~ ^([0-9]{4,5})(-([0-9]{4,5}))?$ ]] ||
      die "Invalid --preview-ports ${PREVIEW_PORTS}: use a range such as 8100-8199."
    first="${BASH_REMATCH[1]}"
    last="${BASH_REMATCH[3]:-${first}}"
    ((first >= 1024 && first <= last && last <= 65535 && last - first < 1000)) ||
      die "Invalid --preview-ports ${PREVIEW_PORTS}: up to 1000 ports between 1024 and 65535."
    local port
    for port in 8000 8080 8090; do
      ((port < first || port > last)) ||
        die "--preview-ports ${PREVIEW_PORTS} includes port ${port}, which the control plane uses."
    done
    PREVIEW_PORTS="${first}-${last}"
  fi
  if [[ -n "${PREVIEW_DOMAIN}" ]]; then
    PREVIEW_DOMAIN="$(bare_domain "${PREVIEW_DOMAIN,,}")"
    [[ "${PREVIEW_DOMAIN}" =~ ^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$ && "${PREVIEW_DOMAIN}" == *.* ]] ||
      die "Invalid --preview-domain: ${PREVIEW_DOMAIN}"
    # Below a host name with a dot the previews share the web app's site (the
    # backend's rule); any other domain is a site of its own.
    local same_site=0
    if [[ "${host}" == *.* && ! "${host}" =~ ^[0-9.]+$ &&
      ( "${PREVIEW_DOMAIN}" == "${host}" || "${PREVIEW_DOMAIN}" == *".${host}" ) ]]; then
      same_site=1
    fi
    if [[ "${url}" != https://* && "${same_site}" -eq 0 ]]; then
      die "A preview domain outside ${host} needs HTTPS: its login cookie reaches the web app's iframe only as SameSite=None; Secure."
    fi
  fi
}

collect_runner_settings() {
  local env_file="${INSTALL_DIR}/runner/.env" current_url current_token keep=0
  current_url="$(env_value "${env_file}" RUNNER_BACKEND_URL)"
  current_token="$(env_value "${env_file}" RUNNER_API_TOKEN)"
  # Updates keep the configuration; so do runs without a terminal.
  if [[ "${ACTION}" == update || "${ACTION}" == runner-update || "${TTY}" -eq 0 ]]; then keep=1; fi

  if [[ "${ACTION}" == full ]]; then
    BACKEND_URL="${LOCAL_BACKEND_URL}"
  elif [[ -z "${BACKEND_URL}" ]]; then
    if [[ -n "${current_url}" && "${keep}" -eq 1 ]]; then
      BACKEND_URL="${current_url}"
    elif [[ "${ACTION}" == update && "${MODE}" == full ]]; then
      BACKEND_URL="${LOCAL_BACKEND_URL}"
    else
      ask BACKEND_URL "Control plane URL (e.g. https://opencuria.example.com)" "${current_url}"
    fi
  fi
  BACKEND_URL="${BACKEND_URL%/}"
  [[ "${BACKEND_URL}" =~ ^(https?|wss?)://[A-Za-z0-9.:_-]+$ ]] ||
    die "Invalid control plane URL: '${BACKEND_URL}' (use https://host[:port], --url)."
  RUNNER_INSECURE=false
  if [[ "${BACKEND_URL}" =~ ^(http|ws):// ]] && ! loopback_url "${BACKEND_URL}"; then
    # An update keeps the plain HTTP connection accepted at installation.
    if [[ "${keep}" -eq 1 && "${BACKEND_URL}" == "${current_url}" &&
      "$(env_value "${env_file}" RUNNER_ALLOW_INSECURE_BACKEND)" == true ]]; then
      INSECURE_HTTP=1
    fi
    allow_plain_http "The runner would send its token unencrypted to ${BACKEND_URL}"
    RUNNER_INSECURE=true
  fi

  if [[ -z "${RUNNER_TOKEN}" ]]; then
    # The local runner of a full installation keeps its token.
    if [[ -n "${current_token}" && ( "${keep}" -eq 1 || "${ACTION}" == full ) ]]; then
      RUNNER_TOKEN="${current_token}"
    elif [[ -n "${current_token}" ]]; then
      ask_secret RUNNER_TOKEN "Runner token (empty: keep the current one)"
      RUNNER_TOKEN="${RUNNER_TOKEN:-${current_token}}"
    elif [[ "${MODE}" == full && "${BACKEND_URL}" == "${LOCAL_BACKEND_URL}" &&
      "${SERVER_READY}" -eq 0 ]]; then
      RUNNER_TOKEN="$(runner_token)" # registered by the control plane bootstrap
    else
      info "Create a runner token in the web app: Settings > Runners > Register Runner."
      ask_secret RUNNER_TOKEN "Runner token"
      [[ -n "${RUNNER_TOKEN}" ]] ||
        die "This runner has no token: create one under Settings > Runners > Register Runner and pass it with --token."
    fi
  fi
  [[ "${RUNNER_TOKEN}" =~ ^[A-Za-z0-9_-]{16,}$ ]] || die "This does not look like a runner token."
}

check_runner_host() {
  [[ "$(uname -m)" == "x86_64" ]] || die "The runner needs an x86_64 host."
  [[ -e /dev/kvm ]] ||
    die "/dev/kvm is missing. Enable hardware (or nested) virtualization for this host."
  command -v apt-get >/dev/null || die "The runner installer supports Debian and Ubuntu (apt)."
  has_systemd || die "The runner needs systemd."
}

check_ports_free() {
  # Our own proxies may hold the ports of an earlier, unfinished installation.
  [[ "${SERVER_ENV}" -eq 0 && "${#CP_CONTAINERS[@]}" -eq 0 && "${PROXY_ENV}" -eq 0 &&
    "${#PUSH_CONTAINERS[@]}" -eq 0 ]] || return 0
  command -v ss >/dev/null || return 0
  local port hint="run the control plane behind your own reverse proxy (README)"
  with_server || hint="run the push proxy behind your own reverse proxy (push-proxy/README.md)"
  for port in 80 443; do
    [[ "${port}" == 80 ]] || ! with_server || server_https || continue
    if [[ -n "$(ss -Hltn "( sport = :${port} )")" ]]; then
      die "Port ${port} is already in use. Free it, or ${hint}."
    fi
  done
}

check_backend_reachable() {
  local url="${BACKEND_URL/#ws/http}/api/v1/health/" # ws(s):// speaks http(s) too
  curl -fsS --max-time 15 -o /dev/null "${url}" ||
    die "Cannot reach the control plane at ${url} from this host."
}

# loopback_url URL: whether URL points at this host (localhost or 127.0.0.0/8).
loopback_url() {
  local host="${1#*://}"
  host="${host%%:*}"
  [[ "${host}" == localhost || "${host}" =~ ^127\.[0-9.]+$ ]]
}

public_url_for() {
  if [[ "$1" =~ ^[0-9.]+$ || "$1" != *.* ]]; then
    printf 'http://%s' "$1"
  else
    printf 'https://%s' "$1"
  fi
}
