# Sourced by install.sh: moves an installation from before releases to them.
# LEGACY(single-compose-project): before releases the whole control plane was one
# Compose project with fixed container names (opencuria_backend, ...), its proxy named
# the containers itself, and images came by tag. Its containers stop only when the new
# release is healthy, stay until the end of the update, and start again if it fails.
# shellcheck shell=bash

UNVERSIONED_SERVICES=(proxy webapp backend recovery execution)

unversioned_name() { inspect "$(infra_container "$1")" '{{.Name}}' | sed 's|^/||'; }

# pin_unversioned_proxy: the containers of a release answer to the names "backend" and
# "webapp" as well, which the old proxy forwards to. Name its own containers instead.
pin_unversioned_proxy() {
  local container file="${INSTALL_DIR}/Caddyfile" backend webapp out
  container="$(infra_container proxy)"
  if ! container_running "${container}" || [[ ! -f "${file}" ]]; then return 0; fi
  backend="$(unversioned_name backend)" webapp="$(unversioned_name webapp)"
  [[ -n "${backend}" && -n "${webapp}" ]] || return 0
  out="$(sed -E "/reverse_proxy/{s/([ \t])backend:8000/\1${backend}:8000/g;s/([ \t])webapp:80([^0-9]|\$)/\1${webapp}:80\2/g}" "${file}")"
  # Written in place: the container has this very file mounted.
  [[ "${out}" == "$(cat "${file}")" ]] || printf '%s\n' "${out}" >"${file}"
  reload_unversioned_proxy "${container}" || die "The proxy did not take over its configuration (see above)."
}

reload_unversioned_proxy() {
  local out
  out="$(docker container exec "$1" caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile 2>&1)" ||
    { caddy_error "${out}"; return 1; }
}

unpin_unversioned_proxy() {
  local container file="${INSTALL_DIR}/Caddyfile"
  [[ -f "${SAVED_DIR}/Caddyfile" ]] || return 0
  cmp -s "${SAVED_DIR}/Caddyfile" "${file}" || cat "${SAVED_DIR}/Caddyfile" >"${file}"
  container="$(infra_container proxy)"
  if container_running "${container}"; then
    reload_unversioned_proxy "${container}" || docker container restart "${container}" >/dev/null
  fi
}

# stop_unversioned: free the ports for the gateway. What holds none stops first, because
# the old recovery does not hear the signal and is ended by force; then the others at once.
stop_unversioned() {
  stop_unversioned_services recovery execution
  stop_unversioned_services proxy webapp backend
}

stop_unversioned_services() {
  local service containers=()
  for service in "$@"; do
    lines_to containers "$(printf '%s\n' "${containers[@]}" "$(infra_container "${service}")")"
  done
  [[ "${#containers[@]}" -eq 0 ]] || docker container stop -t 20 "${containers[@]}" >/dev/null
}

start_unversioned() { # as they ran before the update
  local service container
  for service in backend execution webapp recovery proxy; do
    container="$(infra_container "${service}")"
    [[ -n "${container}" ]] || continue
    docker container start "${container}" >/dev/null || warn "Could not start ${service} again."
  done
}

unversioned_serves() { # until the old API is healthy again and answers on its port
  local container deadline=$(($(uptime_s) + 300))
  container="$(infra_container backend)"
  wait_for_backend "${container}" 300 || return 1
  until answers "$(container_url "${container}" 8000)/api/v1/health/"; do
    (($(uptime_s) < deadline)) || return 1
    sleep 1
  done
}

remove_unversioned() {
  local service container
  for service in "${UNVERSIONED_SERVICES[@]}"; do
    container="$(infra_container "${service}")"
    [[ -z "${container}" ]] || docker container rm -f "${container}" >/dev/null
  done
  rm -f "${INSTALL_DIR}/Caddyfile"
}
