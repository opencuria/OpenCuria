# Sourced by install.sh: the gateway (Caddy in compose.yml), which always runs and
# forwards to the release that gateway/active.release names.
# shellcheck shell=bash

# preview_directives: what every preview site does. All requests go to the
# backend; the code a page loads, which dev servers send unbundled and
# uncompressed, is compressed. Browsers name those requests (Sec-Fetch-Dest, on
# HTTPS). Pages, API answers and streams pass as they are: nothing secret is
# compressed next to input of others (BREACH) and nothing is held back.
preview_directives() {
  printf '\t@code header_regexp Sec-Fetch-Dest ^(script|style|worker)$\n'
  printf '\tencode @code zstd gzip\n'
  printf '\timport backend\n'
}

# preview_ports_only HOST PORT...: refuse what does not ask for a preview. These ports
# are open to everyone, while the backend serves Django's admin to its other names.
preview_ports_only() {
  local host="${1//./\\.}"
  host="${host//\[/\\[}" host="${host//\]/\\]}"
  shift
  (IFS='|'; printf '\t@elsewhere not header_regexp Host (?i)^%s:(%s)$\n' "${host}" "$*")
  printf '\trespond @elsewhere 404\n'
}

# preview_site: the Caddy site of the web previews in .env, if any. Every preview
# host reaches the backend, which picks the preview by host. On HTTPS each
# preview host gets its certificate on its first visit, usually the backend's own
# (on_demand_tls in the Caddyfile asks the backend whether the preview exists).
preview_site() {
  local env_file="${INSTALL_DIR}/.env" domain ports url host first last port
  domain="$(env_value "${env_file}" PREVIEW_DOMAIN)"
  ports="$(env_value "${env_file}" PREVIEW_PORTS)"
  url="$(env_value "${env_file}" PUBLIC_URL)"
  if [[ -n "${domain}" ]]; then
    printf '\n# Web previews on %s, added by install.sh.\n' "${domain}"
    if [[ "${url}" == https://* ]]; then
      printf '*.%s {\n\ttls {\n\t\ton_demand\n\t}\n' "${domain}"
      printf '\theader Strict-Transport-Security "max-age=31536000"\n'
    else
      printf 'http://*.%s {\n' "${domain}"
    fi
    preview_directives
    printf '}\n'
  elif [[ -n "${ports}" ]]; then
    host="${url#*://}"
    host="${host%%/*}"
    [[ "${host}" == *"]" ]] || host="${host%:*}"
    first="${ports%-*}"
    last="${ports#*-}"
    local addresses=() numbers=()
    # Caddy site addresses name single ports; one site lists them all.
    for ((port = first; port <= last; port++)); do
      numbers+=("${port}")
      if [[ "${url}" == https://* ]]; then
        addresses+=("https://${host}:${port}")
      else
        addresses+=("http://:${port}")
      fi
    done
    printf '\n# Web previews on ports %s, added by install.sh.\n' "${ports}"
    (IFS=,; printf '%s {\n' "${addresses[*]}") | sed 's/,/, /g'
    preview_ports_only "${host}" "${numbers[@]}"
    preview_directives
    printf '}\n'
  fi
}

# The site of a push proxy next to the control plane, from its own Caddyfile.
push_site() {
  local domain="${PROXY_DOMAIN}"
  [[ -n "${domain}" ]] || domain="$(env_value "${PUSH_DIR}/.env" PUSH_PROXY_DOMAIN)"
  push_proxy_here && [[ -n "${domain}" ]] || return 0
  printf '\n# Push proxy on this host (%s), added by install.sh.\n' "${PUSH_DIR}"
  sed -e '/^#/d' -e "s/{\$PUSH_PROXY_DOMAIN}/${domain}/" "$1/push-proxy/Caddyfile"
}

# render_gateway DIR: the gateway's Caddyfile by the release in DIR. Without the
# bundled HTTPS proxy only the ports for the admin's own reverse proxy remain.
render_gateway() {
  local site
  cat "$1/Caddyfile"
  if server_caddy; then
    site="$(cat "$1/installer/public.caddy")"
    site=${site/__PUBLIC_URL__/"$(env_value "${INSTALL_DIR}/.env" PUBLIC_URL)"}
    printf '%s\n' "${site}"
    preview_site
    push_site "$1"
  fi
}

caddy_error() { # the last lines Caddy printed, on the terminal
  local line
  while IFS= read -r line; do say "" "    | " "${line}"; done < <(tail -n 5 <<<"$1" | cut -c 1-300)
}

# check_gateway_file FILE IMAGE [new]: whether Caddy accepts gateway/FILE, the one that runs
# or, when none does and with "new", that of IMAGE.
check_gateway_file() {
  local out container command=(caddy validate --config "/etc/caddy/$1" --adapter caddyfile)
  container="$(infra_container gateway)"
  if [[ -z "${3:-}" ]] && container_running "${container}"; then
    out="$(docker container exec "${container}" "${command[@]}" 2>&1)" && return 0
  else
    out="$(docker run --rm --network none -v "${GATEWAY_DIR}:/etc/caddy:ro" "$2" "${command[@]}" 2>&1)" &&
      return 0
  fi
  caddy_error "${out}"
  return 1
}

# reload_gateway: Caddy takes over a changed Caddyfile and does nothing without a change.
reload_gateway() {
  local out container
  container="$(infra_container gateway)"
  container_running "${container}" || return 0 # reads the file at its start
  # Connections that arrive during a reload move to the new listener (Linux 5.14).
  nsenter "--net=/proc/$(inspect "${container}" '{{.State.Pid}}')/ns/net" \
    sysctl -qw net.ipv4.tcp_migrate_req=1 >/dev/null 2>&1 || true
  out="$(docker container exec "${container}" caddy reload --config /etc/caddy/Caddyfile \
    --adapter caddyfile 2>&1)" && return 0
  caddy_error "${out}"
  return 1
}

# point_gateway ID: requests go to release ID, by the configuration of the release being
# installed. A new Caddyfile takes effect first, still with the old release behind it;
# then one rename moves the traffic.
point_gateway() {
  local dir="${RELEASES_DIR}/${JOURNAL[to]}"
  install -d -m 755 "${GATEWAY_DIR}"
  render_gateway "${dir}" | replace_file "${GATEWAY_DIR}/Caddyfile.next" 644
  if ! cmp -s "${GATEWAY_DIR}/Caddyfile.next" "${GATEWAY_DIR}/Caddyfile"; then
    check_gateway_file Caddyfile.next "$(compose_image "${dir}/compose.yml" gateway)" ||
      die "Caddy does not accept the configuration of the gateway (see above)."
    mv -f "${GATEWAY_DIR}/Caddyfile.next" "${GATEWAY_DIR}/Caddyfile"
    flush "${GATEWAY_DIR}"
  fi
  rm -f "${GATEWAY_DIR}/Caddyfile.next"
  reload_gateway || die "The gateway did not apply its new configuration (see above)."
  forward_to "$1"
}

forward_to() { # forward_to ID: the release the gateway asks, from the next request on
  [[ "$(cat "${GATEWAY_DIR}/active.release" 2>/dev/null)" == "${1//./-}" ]] ||
    printf '%s' "${1//./-}" | replace_file "${GATEWAY_DIR}/active.release" 644
}

# answers URL: on this host, so never through a proxy that the environment names.
answers() { curl -fsS --noproxy '*' --max-time 10 -o /dev/null "$1" 2>/dev/null; }

# wait_for_gateway ID [SECONDS]: until release ID serves through the ports of this host.
# With SECONDS its container is new.
wait_for_gateway() {
  local deadline=$(($(uptime_s) + ${2:-60})) container backend webapp
  container="$(infra_container gateway)"
  until [[ "$(docker container exec "${container}" cat /etc/caddy/active.release 2>/dev/null)" == "${1//./-}" ]] &&
    backend="$(container_url "${container}" 8000)" && answers "${backend}/api/v1/health/" &&
    webapp="$(container_url "${container}" 8080)" && answers "${webapp}/"; do
    (($(uptime_s) < deadline)) && ! keeps_crashing ${2:+gateway} || return 1
    sleep 1
  done
}

# start_gateway: the gateway's container as compose.yml describes it; it is recreated
# only when its image or its ports changed.
start_gateway() { infra_compose up -d --no-deps gateway; }

create_gateway() { # its container by the release being installed, not started yet
  install_compose_files "${RELEASES_DIR}/${JOURNAL[to]}"
  infra_compose up --no-start --no-deps gateway ||
    die "Docker could not create the gateway: $(tail -n 1 "${LOG_FILE}")"
}

gateway_ports() { # the ports the gateway publishes by .env, one per line
  local value port
  for value in "$(published_url BACKEND_PORT 127.0.0.1:8000)" "$(published_url WEBAPP_PORT 127.0.0.1:8080)"; do
    printf '%s\n' "${value##*:}"
  done
  server_caddy || return 0
  printf '80\n'
  ! server_https || printf '443\n'
  value="${PREVIEW_PORTS:-$(env_value "${INSTALL_DIR}/.env" PREVIEW_PORTS)}"
  [[ -n "${value}" ]] || return 0
  for ((port = ${value%-*}; port <= ${value#*-}; port++)); do printf '%s\n' "${port}"; done
}

check_address() { # check_address SETTING: this host has the address it names, if any
  local host
  host="$(published_url "$1" 127.0.0.1:0)"
  host="${host#http://}"
  host="${host%:*}"
  host="${host//[\[\]]/}"
  [[ "${host}" != 127.* && "${host}" != ::1 && "$(cat /proc/sys/net/ipv4/ip_nonlocal_bind 2>/dev/null)" != 1 ]] || return 0
  ! command -v ip >/dev/null || [[ "$(ip route get "${host}" 2>/dev/null)" == local* ]] ||
    die "$1 in ${INSTALL_DIR}/.env names ${host}, which is not an address of this host. Nothing was changed."
}

# check_gateway_ports: an address of another host or a port that something else holds
# would keep the gateway from starting again, so find out before anything changes.
check_gateway_ports() {
  local container containers=() own="" used busy
  check_address BACKEND_PORT
  check_address WEBAPP_PORT
  command -v ss >/dev/null || return 0
  # The control plane's containers now, and a push proxy that hands its ports over.
  mapfile -t containers < <(
    for service in gateway proxy backend webapp; do infra_container "${service}"; done
    [[ "${WITH_PROXY}" -eq 0 ]] || container_of "${PUSH_PROJECT}" caddy
  )
  for container in "${containers[@]}"; do
    own+="$(docker container port "${container}" 2>/dev/null | sed 's/.*://')"$'\n' || true
  done
  used="$(ss -Hltn | awk '{ sub(/.*:/, "", $4); print $4 }')"
  busy="$(gateway_ports | awk -v own="${own//$'\n'/ }" -v used="${used//$'\n'/ }" '
    BEGIN { split(own, o, " "); for (i in o) mine[o[i]]; split(used, u, " "); for (i in u) taken[u[i]] }
    !busy && ($1 in taken) && !($1 in mine) { busy = $1 }
    END { print busy }')"
  [[ -z "${busy}" ]] ||
    die "Something else on this host listens on port ${busy}, which the control plane needs. Free it or change ${INSTALL_DIR}/.env."
}
