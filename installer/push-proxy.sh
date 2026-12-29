# Sourced by install.sh: the push proxy, a Compose project of its own
# (push-proxy/compose.yml), alone or next to a control plane.
# shellcheck shell=bash

# Apps reach the push proxy over HTTPS only: a domain name, never an IP address.
valid_proxy_domain() {
  [[ "$1" =~ ^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$ &&
    ! "$1" =~ ^[0-9.]+$ ]]
}

push_platforms() { # "iOS", "Android" or "iOS and Android"
  local platforms=()
  if [[ -n "${APNS_KEY_FILE}" ]]; then platforms+=(iOS); fi
  if [[ -n "${FCM_KEY_FILE}" ]]; then platforms+=(Android); fi
  printf '%s' "${platforms[0]}${platforms[1]:+ and ${platforms[1]}}"
}

validate_proxy_env() {
  require_env "${PUSH_DIR}/.env" PUSH_PROXY_DOMAIN
  [[ -s "${PUSH_DIR}/secrets/handle_keys" ]] ||
    die "${PUSH_DIR}/secrets/handle_keys is missing. Restore it from your backup, or uninstall OpenCuria to start over."
}

collect_proxy_settings() {
  if [[ "${PROXY_ENV}" -eq 1 ]]; then
    validate_proxy_env
    if [[ -n "${PROXY_DOMAIN}${APNS_KEY_FILE}${APNS_KEY_ID}${APNS_TEAM_ID}${FCM_KEY_FILE}${PUSH_APP_IDS}" ]]; then
      warn "Push proxy options are ignored for an existing push proxy; its settings in ${PUSH_DIR}/.env stay."
    fi
    PROXY_DOMAIN="$(env_value "${PUSH_DIR}/.env" PUSH_PROXY_DOMAIN)"
    return 0
  fi
  PROXY_NEW=1

  if [[ -z "${PROXY_DOMAIN}" ]]; then
    ask PROXY_DOMAIN "Push proxy domain pointing to this host (e.g. push.example.com)"
  fi
  PROXY_DOMAIN="$(bare_domain "${PROXY_DOMAIN,,}")"
  valid_proxy_domain "${PROXY_DOMAIN}" ||
    die "The push proxy needs its own domain name (--proxy-domain); apps reach it over HTTPS only."
  local server_host="${DOMAIN}"
  if [[ "${SERVER_ENV}" -eq 1 ]]; then
    server_host="$(env_value "${INSTALL_DIR}/.env" PUBLIC_URL)"
    server_host="${server_host#*://}"
    server_host="${server_host%%[:/]*}"
  fi
  if proxy_colocated && [[ "${PROXY_DOMAIN}" == "${server_host,,}" ]]; then
    die "The push proxy needs its own domain, not the control plane's (${server_host})."
  fi

  # Interactively, ask for both platforms unless a key was passed on the command line.
  local ask_keys=0 key_id=""
  if [[ -z "${APNS_KEY_FILE}${FCM_KEY_FILE}" ]]; then ask_keys=1; fi
  if [[ "${ask_keys}" -eq 1 ]]; then
    info "The push proxy holds the push keys of the app it serves (iOS, Android or both)."
    ask APNS_KEY_FILE "APNs auth key file, AuthKey_<ID>.p8 (empty: no iOS)"
  fi
  if [[ -n "${APNS_KEY_FILE}" ]]; then
    [[ -f "${APNS_KEY_FILE}" && -r "${APNS_KEY_FILE}" ]] || die "APNs key not found: ${APNS_KEY_FILE}"
    grep -q -- '-----BEGIN PRIVATE KEY-----' "${APNS_KEY_FILE}" ||
      die "${APNS_KEY_FILE} is not an APNs auth key (.p8)."
    if [[ "${APNS_KEY_FILE##*/}" =~ ^AuthKey_([A-Z0-9]{10})\.p8$ ]]; then
      key_id="${BASH_REMATCH[1]}"
    fi
    [[ -n "${APNS_KEY_ID}" ]] || ask APNS_KEY_ID "APNs key ID" "${key_id}"
    [[ -n "${APNS_TEAM_ID}" ]] || ask APNS_TEAM_ID "Apple team ID"
    [[ "${APNS_KEY_ID}" =~ ^[A-Z0-9]{10}$ ]] ||
      die "A valid APNs key ID (10 characters) is required (--apns-key-id)."
    [[ "${APNS_TEAM_ID}" =~ ^[A-Z0-9]{10}$ ]] ||
      die "A valid Apple team ID (10 characters) is required (--apns-team-id)."
  fi
  if [[ "${ask_keys}" -eq 1 ]]; then
    ask FCM_KEY_FILE "Firebase service account file, .json (empty: no Android)"
  fi
  if [[ -n "${FCM_KEY_FILE}" ]]; then
    [[ -f "${FCM_KEY_FILE}" && -r "${FCM_KEY_FILE}" ]] ||
      die "Firebase service account not found: ${FCM_KEY_FILE}"
    { grep -q '"private_key"' "${FCM_KEY_FILE}" && grep -q '"client_email"' "${FCM_KEY_FILE}"; } ||
      die "${FCM_KEY_FILE} is not a Firebase service account (JSON with client_email and private_key)."
  fi
  [[ -n "${APNS_KEY_FILE}${FCM_KEY_FILE}" ]] ||
    die "The push proxy needs an APNs key (--apns-key) and/or a Firebase service account (--fcm-key)."

  if [[ -z "${PUSH_APP_IDS}" ]]; then
    ask PUSH_APP_IDS "App IDs it serves (bundle IDs / package names)" "${PUSH_APP_IDS_DEFAULT}"
  fi
  PUSH_APP_IDS="${PUSH_APP_IDS// /}"
  [[ "${PUSH_APP_IDS}" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*(,[A-Za-z0-9][A-Za-z0-9._-]*)*$ ]] ||
    die "Invalid app IDs: ${PUSH_APP_IDS} (comma-separated bundle IDs / package names, --push-app-ids)."
}

# The end-to-end encrypted push proxy the control plane sends mobile push through:
# the one on this host, else the proxy of the published app. Empty turns push off.
push_proxy_url() {
  if [[ "${WITH_PROXY}" -eq 1 ]]; then
    printf 'https://%s' "${PROXY_DOMAIN}"
  else
    printf 'https://push.opencuria.dev'
  fi
}

handle_key() { head -c 64 /dev/urandom | base64 | tr -d '\n'; } # AES-256-SIV

# The handle key and the provider keys go to secrets/ (secure_proxy_secrets);
# .env, written last, holds no secret.
write_proxy_env() {
  local secrets="${PUSH_DIR}/secrets"
  install -d -m 755 "${PUSH_DIR}"
  install -d -m 700 "${secrets}"
  install -m 600 /dev/null "${secrets}/handle_keys"
  handle_key >"${secrets}/handle_keys"
  if [[ -n "${APNS_KEY_FILE}" ]]; then install -m 600 "${APNS_KEY_FILE}" "${secrets}/apns.p8"; fi
  if [[ -n "${FCM_KEY_FILE}" ]]; then install -m 600 "${FCM_KEY_FILE}" "${secrets}/firebase.json"; fi
  {
    cat <<EOF
# Written by install.sh; compose.yml shows how each value is used. Back up this
# file and secrets/: without secrets/handle_keys every device has to register again.
PUSH_PROXY_TAG=$(channel_name)
PUSH_PROXY_DOMAIN=${PROXY_DOMAIN}
EOF
    if [[ -n "${APNS_KEY_FILE}" ]]; then
      printf 'APNS_TEAM_ID=%s\nAPNS_KEY_ID=%s\nAPNS_PRIVATE_KEY_FILE=/run/secrets/apns.p8\nAPNS_APP_IDS=%s\n' \
        "${APNS_TEAM_ID}" "${APNS_KEY_ID}" "${PUSH_APP_IDS}"
    fi
    if [[ -n "${FCM_KEY_FILE}" ]]; then
      printf 'FCM_SERVICE_ACCOUNT_FILE=/run/secrets/firebase.json\nFCM_APP_IDS=%s\n' "${PUSH_APP_IDS}"
    fi
  } | replace_file "${PUSH_DIR}/.env" 600
}

# Only the container's user reads the keys; also repairs keys copied in by hand.
secure_proxy_secrets() {
  local secrets
  secrets="${PUSH_DIR}/secrets"
  chown -hR "${PUSH_UID}:${PUSH_UID}" "${secrets}"
  chmod 700 "${secrets}"
  find "${secrets}" -type f -exec chmod 600 {} +
}

# proxy_layout: which Compose files and profiles the push proxy runs with, as
# arguments of set_env_values, one per line.
proxy_layout() {
  if proxy_behind_server_caddy; then
    printf '%s\n' COMPOSE_FILE compose.yml:compose.colocated.yml COMPOSE_PROFILES "" \
      CONTROL_PLANE_NETWORK "${COMPOSE_PROJECT}_edge"
  elif proxy_colocated; then
    # The admin's reverse proxy holds ports 80/443 and forwards to 127.0.0.1:8090.
    printf '%s\n' COMPOSE_FILE compose.yml COMPOSE_PROFILES ""
  else
    printf '%s\n' COMPOSE_FILE compose.yml COMPOSE_PROFILES tls
  fi
}

# A control plane's gateway takes over ports 80/443 from a push proxy installed on
# its own before.
release_proxy_ports() {
  [[ "${WITH_PROXY}" -eq 1 && "${PROXY_ENV}" -eq 1 ]] && proxy_behind_server_caddy || return 0
  [[ ",$(env_value "${PUSH_DIR}/.env" COMPOSE_PROFILES)," == *,tls,* ]] || return 0
  step "Handing ports 80/443 of the push proxy to the control plane"
  push_compose --profile tls rm -fs caddy ||
    die "Could not stop the push proxy's HTTPS proxy. Inspect: cd ${PUSH_DIR} && docker compose ps"
}

# step_push: the push proxy of the release. A new image that does not become healthy
# gives way to the one before.
step_push() {
  local env_file="${PUSH_DIR}/.env" behind=0 wanted=0 dir="${RELEASES_DIR}/${JOURNAL[to]}"
  local file saved="${UPDATE_DIR}/push" values=() layout=()
  step "Setting up the push proxy in ${PUSH_DIR}"
  if [[ ! -d "${saved}" ]]; then # else a second attempt after a crash
    rm -rf "${saved}.partial"
    install -d -m 700 "${saved}.partial"
    for file in .env compose.yml compose.colocated.yml Caddyfile; do
      [[ ! -f "${PUSH_DIR}/${file}" ]] || cp -p "${PUSH_DIR}/${file}" "${saved}.partial/"
    done
    sync # before the originals change
    mv "${saved}.partial" "${saved}"
    flush "${UPDATE_DIR}"
  fi
  for file in compose.yml compose.colocated.yml Caddyfile; do
    replace_file "${PUSH_DIR}/${file}" 644 <"${dir}/push-proxy/${file}"
  done
  secure_proxy_secrets
  values=(PUSH_PROXY_TAG "$(channel_name)" PUSH_PROXY_IMAGE "$(release_value "${JOURNAL[to]}" images/push-proxy)"
    CADDY_IMAGE "$(compose_image "${dir}/compose.yml" gateway)")
  # An installed proxy keeps its layout, including changes made to it, until it
  # moves behind or away from a control plane's gateway. A first attempt that crashed
  # has already written the new one, so the saved file tells.
  if [[ "$(env_value "${saved}/.env" COMPOSE_FILE)" == *compose.colocated.yml* ]]; then behind=1; fi
  if proxy_behind_server_caddy; then wanted=1; fi
  if [[ "${JOURNAL[proxy]}" == new || "${behind}" -ne "${wanted}" ]]; then
    mapfile -t layout < <(proxy_layout)
    values+=("${layout[@]}")
  fi
  set_env_values "${env_file}" "${values[@]}"
  if ! start_push_proxy; then
    show_container_log "$(container_of "${PUSH_PROJECT}" push-proxy)" 20
    if [[ -f "${saved}/compose.yml" ]]; then
      for file in .env compose.yml compose.colocated.yml Caddyfile; do
        [[ ! -f "${saved}/${file}" ]] || replace_file "${PUSH_DIR}/${file}" <"${saved}/${file}"
      done
      # Where the gateway of a control plane has the ports now, it goes behind that one.
      [[ "${#layout[@]}" -eq 0 ]] || set_env_values "${env_file}" "${layout[@]}"
      start_push_proxy || die "The push proxy does not start any more (log above)."
      die "The new push proxy did not become healthy (log above); the previous one runs again."
    fi
    die "The push proxy did not become healthy (log above). Check ${env_file} and the keys in ${PUSH_DIR}/secrets, then run the installer again."
  fi
  remove_tree "${saved}"
}

start_push_proxy() { push_compose up -d --remove-orphans --wait --wait-timeout 180; }
