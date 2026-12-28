# Sourced by install.sh: the control plane's settings, its first account, and the
# checks a new release has to pass before it gets traffic.
# shellcheck shell=bash

ensure_docker() {
  if ! command -v docker >/dev/null; then
    confirm "Docker is not installed. Install it with the official script from get.docker.com?" ||
      die "Docker is required for the control plane."
    step "Installing Docker"
    curl -fsSL https://get.docker.com | sh || die "Installing Docker failed (see the output above)."
    command -v docker >/dev/null || die "Docker is still not installed."
  fi
  docker compose version >/dev/null 2>&1 ||
    die "Docker is installed without the Compose plugin. Install docker-compose-plugin and re-run."
  start_docker 1
}

# The channel an installation follows; one exact release does not change it.
channel_name() {
  if [[ "${VERSION}" == latest || "${VERSION}" == dev ]] || is_source_release; then
    printf '%s' "${VERSION}"
  elif [[ "${INSTALLED_TAG}" == latest || "${INSTALLED_TAG}" == dev ]]; then
    printf '%s' "${INSTALLED_TAG}"
  elif [[ "${VERSION}" == *-dev.* ]]; then
    printf dev
  else
    printf latest
  fi
}

write_server_env() {
  replace_file "${INSTALL_DIR}/.env" 600 <<EOF
# Written by install.sh; compose.yml and compose.release.yml show how each value is
# used; apply a change with: sudo opencuria update. Keep this file secret and backed
# up: it holds the database password and the encryption key.
OPENCURIA_TAG=$(channel_name)
COMPOSE_PROFILES=proxy
PUBLIC_URL=$(public_url_for "${DOMAIN}")
DJANGO_ALLOWED_HOSTS=${DOMAIN},127.0.0.1
DJANGO_SECRET_KEY=$(random_string 64)
DB_PASSWORD=$(random_string 32)
REDIS_PASSWORD=$(random_string 32)
CREDENTIAL_ENCRYPTION_KEY=$(fernet_key)
PUSH_PROXY_URL=$(push_proxy_url)
EOF
}

# The Compose files of the infrastructure: ours by the settings, then what the admin
# added.
compose_file_value() {
  local value=compose.yml entry entries=()
  if server_caddy; then
    value+=:compose.public.yml
    ! server_https || value+=:compose.https.yml
    [[ -z "${PREVIEW_PORTS}" ]] || value+=:compose.preview-ports.yml
  fi
  IFS=: read -ra entries <<<"$(env_value "${INSTALL_DIR}/.env" COMPOSE_FILE)"
  for entry in "${entries[@]}"; do
    # Files for the layout from before releases name services that moved.
    [[ "${JOURNAL[from]}" != unversioned && " ${COMPOSE_FILES[*]} " != *" ${entry} "* ]] || continue
    value+=":${entry}"
  done
  printf '%s' "${value}"
}

# note_settings: what this run changes in .env, for write_settings, also after a crash:
# the installer that goes on then does not know the options of this one.
note_settings() {
  local values key env_file="${INSTALL_DIR}/.env"
  values=(OPENCURIA_TAG "$(channel_name)" COMPOSE_FILE "$(compose_file_value)")
  for key in PREVIEW_DOMAIN PREVIEW_PORTS; do
    [[ "${!key}" == "$(env_value "${env_file}" "${key}")" ]] || values+=("${key}" "${!key}")
  done
  if [[ "${PROXY_NEW}" -eq 1 ]]; then values+=(PUSH_PROXY_URL "$(push_proxy_url)"); fi
  for key in "${MIRROR_KEYS[@]}"; do
    [[ -z "${!key:-}" ]] || values+=("${key}" "${!key}")
  done
  printf '%s\n' "${values[@]}" | replace_file "${UPDATE_DIR}/settings" 600
}

write_settings() { # in one atomic step
  local values
  mapfile -t values <"${UPDATE_DIR}/settings"
  set_env_values "${INSTALL_DIR}/.env" "${values[@]}"
}

manage() { # manage CONTAINER COMMAND...: manage.py in a running backend container
  local container="$1"
  shift
  timeout --foreground -k 10 "${LIMIT:-120}" docker container exec "${container}" python manage.py "$@"
}

# check_api CONTAINER: whether an API that is healthy also answers from PostgreSQL and
# Redis; the health check asks neither.
check_api() {
  local status
  status="$(http_status "$1" localhost 8000 /api/v1/invitations/preview/ \
    '{"token": "installer-check"}')"
  if [[ ! "${status}" =~ ^[234] ]]; then
    show_container_log "$1" 15
    die "The API is up but answers a request to PostgreSQL and Redis with status ${status:-none}."
  fi
}

check_webapp() { # check_webapp CONTAINER HOST: whether a backend gets the page from HOST
  local status
  status="$(http_status "$1" "$2" 80 /)"
  [[ "${status}" == 200 ]] || die "The new web app does not answer (status ${status:-none})."
}

# The first account and, with a runner on this host, its registration.
create_admin() {
  local args=(--admin-email "${ADMIN_EMAIL}") container
  step "Creating the admin account"
  if with_runner && [[ "${BACKEND_URL}" == "${LOCAL_BACKEND_URL}" ]]; then
    args+=(--runner-name "$(hostname -s)")
  else
    args+=(--no-runner)
  fi
  container="$(release_container "${JOURNAL[to]}" backend)"
  # Secrets travel as environment variables, never as visible arguments.
  OPENCURIA_ADMIN_PASSWORD="${ADMIN_PASSWORD}" OPENCURIA_RUNNER_TOKEN="${RUNNER_TOKEN}" \
    timeout --foreground 300 docker container exec -e OPENCURIA_ADMIN_PASSWORD -e OPENCURIA_RUNNER_TOKEN \
    "${container}" python manage.py bootstrap_deployment "${args[@]}" ||
    die "Creating the admin account failed; run the installer again to retry."
  printf '{"email":"%s","password":"%s"}' "$(json_escape "${ADMIN_EMAIL}")" \
    "$(json_escape "${ADMIN_PASSWORD}")" |
    curl -fsS --noproxy '*' --max-time 60 -o /dev/null -H 'Content-Type: application/json' --data @- \
      "$(container_url "$(infra_container gateway)" 8000)/api/v1/auth/login/" ||
    die "The admin account was created but logging in with it failed."
  replace_file "${INSTALL_DIR}/.bootstrapped" 600 <<<"${ADMIN_EMAIL}"
}
