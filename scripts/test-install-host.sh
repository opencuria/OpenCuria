# Sourced by test-install.sh: stub commands of the fake host (Docker, libvirt,
# systemd, apt, curl and process tools). State lives below ${FAKE}; every call
# is appended to ${FAKE}/calls. Needs STUBS, BIN and SOURCE_TGZ, ALT_SOURCE_TGZ and
# OLD_SOURCE_TGZ.
# shellcheck shell=bash

stub() { cat >"${STUBS}/$1"; chmod +x "${STUBS}/$1"; ln -sf "${STUBS}/$1" "${BIN}/$1"; }

stub docker <<'EOF'
#!/usr/bin/env bash
# Containers, volumes and networks named other_* belong to another project.
# A container file holds its state, image and Compose project; volumes and
# networks carry their project as name prefix.
S="${FAKE}/docker"
mkdir -p "${S}"/{containers,volumes,networks,images}
echo "docker $*" >>"${FAKE}/calls"
if [[ "$1 ${2:-}" == "compose version" ]]; then echo "Docker Compose version v2.30.0"; exit 0; fi
if [[ ! -f "${S}/up" ]]; then
  echo "Cannot connect to the Docker daemon at unix:///var/run/docker.sock." >&2
  exit 1
fi
names() { local f; for f in "$1"/*; do [[ -e "${f}" ]] && basename "${f}"; done; return 0; }
project_filter() { # the project of a --filter label=com.docker.compose.project=NAME
  local a
  for a in "$@"; do [[ "${a}" != label=com.docker.compose.project=* ]] || echo "${a#*=*=}"; done
}
add_container() { # add_container NAME IMAGE PROJECT
  printf 'running\n%s\n%s\n' "$2" "$3" >"${S}/containers/$1"
  printf '%s\n' "$2" >"${S}/images/$(printf '%s' "$2" | md5sum | cut -c1-12)"
}
group="$1" sub="${2:-}"
shift 2 || shift
case "${group}" in
  info) exit 0 ;;
  compose)
    while [[ "${sub}" == --profile ]]; do sub="$2"; shift 2; done
    project=opencuria
    [[ "${PWD}" != */push-proxy ]] || project=opencuria-push
    echo "compose[${project}] ${sub} $*" >>"${FAKE}/calls"
    case "${sub}" in
      pull)
        # Ctrl-C: SIGINT to the installer's process group.
        [[ ! -f "${FAKE}/pull_interrupted" ]] || { kill -INT 0; exit 130; }
        [[ ! -f "${FAKE}/pull_fails" ]] || { echo "pull access denied" >&2; exit 1; }
        ;;
      up)
        if [[ "${project}" == opencuria-push ]]; then
          [[ -s secrets/handle_keys ]] ||
            { echo "PUSH_PROXY_HANDLE_KEYS_FILE must point to a readable UTF-8 file" >&2; exit 1; }
          if [[ "$(sed -n 's/^COMPOSE_FILE=//p' .env)" == *compose.colocated.yml* ]]; then
            net="$(sed -n 's/^CONTROL_PLANE_NETWORK=//p' .env)"
            [[ -e "${S}/networks/${net}" ]] ||
              { echo "network ${net} declared as external, but could not be found" >&2; exit 1; }
          fi
          [[ ! -f "${FAKE}/push_unhealthy" ]] ||
            { echo "container opencuria_push_proxy is unhealthy" >&2; exit 1; }
          add_container opencuria_push_proxy ghcr.io/opencuria/push-proxy:latest opencuria-push
          if [[ ",$(sed -n 's/^COMPOSE_PROFILES=//p' .env)," == *,tls,* ]]; then
            add_container opencuria_push_caddy caddy:2-alpine opencuria-push
            touch "${S}/volumes/opencuria-push_caddy-data" "${S}/volumes/opencuria-push_caddy-config"
          fi
          touch "${S}/networks/opencuria-push_push-net"
          exit 0
        fi
        for key in DB_PASSWORD REDIS_PASSWORD; do
          grep -q "^${key}=." .env ||
            { echo "required variable ${key} is missing a value" >&2; exit 1; }
        done
        services=(db redis backend execution webapp recovery)
        # Compose creates the edge network only for the bundled Caddy (profile proxy).
        caddy=0
        [[ ",$(sed -n 's/^COMPOSE_PROFILES=//p' .env)," != *,proxy,* ]] || caddy=1
        [[ "${caddy}" -eq 0 ]] || services+=(proxy)
        for c in "${services[@]}"; do
          case "${c}" in
            db) image=postgres:16-alpine ;; redis) image=redis:7-alpine ;;
            proxy) image=caddy:2-alpine ;; webapp) image=ghcr.io/opencuria/webapp:latest ;;
            *) image=ghcr.io/opencuria/backend:latest ;;
          esac
          add_container "opencuria_${c}" "${image}" opencuria
        done
        for v in pgdata redisdata backend-runtime caddy-data caddy-config; do
          touch "${S}/volumes/opencuria_${v}"
        done
        touch "${S}/networks/opencuria_opencuria-net"
        [[ "${caddy}" -eq 0 ]] || touch "${S}/networks/opencuria_edge"
        ;;
      exec)
        if [[ "$*" == *"caddy reload"* ]]; then
          grep -qE '^[^#[:space:]].* [{]$' Caddyfile || { echo "Error: adapting config" >&2; exit 1; }
          echo "$*" >>"${FAKE}/caddy_reloads"
        else
          echo "$*" >>"${FAKE}/bootstrap"
        fi
        ;;
      rm) [[ " $* " != *" caddy "* ]] || rm -f "${S}/containers/opencuria_push_caddy" ;;
      logs) echo '{"event": "ConfigError: APNS_PRIVATE_KEY_FILE must contain the P-256 .p8 key"}' ;;
      *) echo "unexpected compose ${sub}" >&2; exit 2 ;;
    esac
    ;;
  container)
    case "${sub}" in
      ls)
        running=0 project="$(project_filter "$@")"
        [[ " $* " != *" status=running "* ]] || running=1
        for n in $(names "${S}/containers"); do
          [[ "${n}" != other_* ]] || continue
          [[ -z "${project}" || "$(sed -n 3p "${S}/containers/${n}")" == "${project}" ]] || continue
          [[ "${running}" -eq 0 || "$(head -n 1 "${S}/containers/${n}")" == running ]] || continue
          echo "${n}"
        done
        ;;
      inspect)
        for n in "$@"; do
          [[ "${n}" != --format && "${n}" != *'{{'* ]] || continue
          sed -n 2p "${S}/containers/${n}"
        done
        ;;
      rm) for n in "$@"; do [[ "${n}" == -f ]] || rm -f "${S}/containers/${n}"; done ;;
      *) exit 2 ;;
    esac
    ;;
  volume)
    case "${sub}" in
      ls) names "${S}/volumes" | grep -v '^other_' | grep "^$(project_filter "$@")_" || true ;;
      inspect) [[ -e "${S}/volumes/$1" ]] ;;
      rm) for n in "$@"; do [[ "${n}" == -f ]] || rm -f "${S}/volumes/${n}"; done ;;
      *) exit 2 ;;
    esac
    ;;
  network)
    case "${sub}" in
      ls) names "${S}/networks" | grep -v '^other_' | grep "^$(project_filter "$@")_" || true ;;
      rm) for n in "$@"; do rm -f "${S}/networks/${n}"; done ;;
      *) exit 2 ;;
    esac
    ;;
  image)
    case "${sub}" in
      ls)
        for id in $(names "${S}/images"); do
          [[ "$(cat "${S}/images/${id}")" != ghcr.io/opencuria/* ]] || echo "${id}"
        done
        ;;
      rm)
        force=0
        for ref in "$@"; do
          if [[ "${ref}" == -f ]]; then force=1; continue; fi
          for id in $(names "${S}/images"); do
            [[ "${id}" == "${ref}" || "$(cat "${S}/images/${id}")" == "${ref}" ]] || continue
            image="$(cat "${S}/images/${id}")"
            if [[ "${force}" -eq 0 ]] && grep -rqxF "${image}" "${S}/containers"; then
              echo "conflict: image is being used by a container" >&2
              exit 1
            fi
            rm -f "${S}/images/${id}"
          done
        done
        ;;
      *) exit 2 ;;
    esac
    ;;
  *) echo "unexpected docker ${group}" >&2; exit 2 ;;
esac
EOF

stub virsh <<'EOF'
#!/usr/bin/env bash
S="${FAKE}/libvirt"
mkdir -p "${S}"/{domains,networks}
echo "virsh $*" >>"${FAKE}/calls"
while [[ "$1" == -q || "$1" == -c ]]; do [[ "$1" == -c ]] && shift; shift; done
if [[ ! -f "${S}/up" ]]; then
  echo "error: failed to connect to the hypervisor" >&2
  exit 1
fi
cmd="$1" name="${2:-}"
dom="${S}/domains/${name}" net="${S}/networks/${name}"
names() { local f; for f in "$1"/*; do [[ -e "${f}" ]] && basename "${f}"; done; return 0; }
case "${cmd}" in
  list)
    for n in $(names "${S}/domains"); do
      [[ " $* " != *" --state-running "* || "$(cat "${S}/domains/${n}")" == running ]] || continue
      echo "${n}"
    done
    echo
    ;;
  net-list) names "${S}/networks"; echo ;;
  domstate) [[ -f "${dom}" ]] || { echo "error: failed to get domain '${name}'" >&2; exit 1; }
    cat "${dom}"; echo ;;
  dominfo) [[ -f "${dom}" ]] ;;
  destroy)
    [[ -f "${dom}" ]] || exit 1
    [[ "$(cat "${dom}")" != "shut off" ]] || { echo "error: domain is not running" >&2; exit 1; }
    echo "shut off" >"${dom}"
    ;;
  undefine)
    [[ -f "${dom}" ]] || exit 1
    if [[ -f "${FAKE}/old_virsh" && " $* " == *" --checkpoints-metadata "* ]]; then
      echo "error: command 'undefine' doesn't support option --checkpoints-metadata" >&2
      exit 1
    fi
    [[ "$(cat "${dom}")" == "shut off" ]] || { echo "error: domain is running" >&2; exit 1; }
    rm -f "${dom}"
    ;;
  net-info) [[ -f "${net}" ]] ;;
  net-destroy)
    [[ -f "${net}" && "$(cat "${net}")" == active ]] || { echo "error: network is not active" >&2; exit 1; }
    echo inactive >"${net}"
    ;;
  net-undefine) [[ -f "${net}" ]] || exit 1; rm -f "${net}" ;;
  *) echo "unexpected virsh ${cmd}" >&2; exit 2 ;;
esac
EOF

stub systemctl <<'EOF'
#!/usr/bin/env bash
S="${FAKE}/systemd"
mkdir -p "${S}"
echo "systemctl $*" >>"${FAKE}/calls"
cmd="$1"
shift
now=0 quiet=0 units=()
for a in "$@"; do
  case "${a}" in
    --now) now=1 ;;
    --quiet | -q) quiet=1 ;;
    -*) ;;
    *) units+=("${a%.service}") ;;
  esac
done
unit_file=/etc/systemd/system/opencuria-runner.service
start() {
  case "$1" in
    docker)
      [[ ! -f "${FAKE}/docker_broken" ]] ||
        { echo "Job for docker.service failed because the control process exited with error code." >&2; return 1; }
      touch "${FAKE}/docker/up"
      ;;
    libvirtd) touch "${FAKE}/libvirt/up" ;;
    opencuria-runner)
      [[ -e "${unit_file}" ]] || { echo "Unit opencuria-runner.service not found." >&2; return 5; }
      [[ "$(readlink "${unit_file}")" != /dev/null ]] ||
        { echo "Unit opencuria-runner.service is masked." >&2; return 1; }
      # journalctl --since: only this start's log lines.
      if [[ -f "${FAKE}/runner_rejected" ]]; then
        echo '{"event": "websocket_connect_error"}' >"${FAKE}/journal"
      else
        echo '{"event": "websocket_connected"}' >"${FAKE}/journal"
      fi
      ;;
  esac
  echo active >"${S}/$1"
}
stop() {
  case "$1" in
    docker) rm -f "${FAKE}/docker/up" ;;
    libvirtd) rm -f "${FAKE}/libvirt/up" ;;
  esac
  echo inactive >"${S}/$1"
}
rc=0
case "${cmd}" in
  start | restart) for u in "${units[@]}"; do start "${u}" || rc=$?; done ;;
  stop) for u in "${units[@]}"; do stop "${u}"; done ;;
  enable)
    for u in "${units[@]}"; do
      if [[ "${u}" == opencuria-runner && "$(readlink "${unit_file}")" == /dev/null ]]; then
        echo "Failed to enable unit: Unit file ${unit_file} is masked." >&2
        exit 1
      fi
      touch "${S}/${u}.enabled"
      [[ "${now}" -eq 0 ]] || start "${u}" || rc=$?
    done
    ;;
  disable) for u in "${units[@]}"; do rm -f "${S}/${u}.enabled"; done ;;
  is-active)
    state="$(cat "${S}/${units[0]}" 2>/dev/null || echo inactive)"
    [[ "${quiet}" -eq 1 ]] || echo "${state}"
    [[ "${state}" == active ]] || rc=3
    ;;
  daemon-reload) [[ ! -f "${FAKE}/daemon_reload_fails" ]] || rc=1 ;;
  reset-failed | cat | unmask) ;;
  *) echo "unexpected systemctl ${cmd}" >&2; rc=2 ;;
esac
exit "${rc}"
EOF

stub journalctl <<'EOF'
#!/usr/bin/env bash
cat "${FAKE}/journal" 2>/dev/null || true
EOF

stub apt-get <<'EOF'
#!/usr/bin/env bash
echo "apt-get $*" >>"${FAKE}/calls"
[[ ! -f "${FAKE}/apt_fails" ]] || { echo "E: Unable to locate package" >&2; exit 100; }
EOF

stub ss <<'EOF'
#!/usr/bin/env bash
[[ ! -f "${FAKE}/port_busy" ]] || echo "LISTEN 0 4096 0.0.0.0:80 0.0.0.0:*"
EOF

stub pgrep <<'EOF'
#!/usr/bin/env bash
[[ -f "${FAKE}/manual_runner" ]] || exit 1
[[ "$1" != -af ]] || echo "4242 /opt/opencuria/runner/.venv/bin/python -m src"
EOF

stub pkill <<'EOF'
#!/usr/bin/env bash
echo "pkill $*" >>"${FAKE}/calls"
[[ -f "${FAKE}/unkillable" ]] || rm -f "${FAKE}/manual_runner"
EOF

stub python3 <<'EOF'
#!/usr/bin/env bash
if [[ "$1" == -m && "$2" == venv ]]; then
  mkdir -p "$3/bin"
  printf '#!/bin/sh\nexit 0\n' >"$3/bin/python"
  chmod +x "$3/bin/python"
  exit 0
fi
[[ "$1" != -c ]] || echo 1
EOF

stub curl <<'EOF'
#!/usr/bin/env bash
echo "curl $*" >>"${FAKE}/calls"
url=""
for a in "$@"; do [[ "${a}" != http*://* ]] || url="${a}"; done
case "${url}" in
  */api/v1/health/)
    [[ ! -f "${FAKE}/backend_down" ]] || { echo "curl: (7) Failed to connect" >&2; exit 7; } ;;
  */api/v1/auth/login/) cat >/dev/null ;;
  https://get.docker.com) echo "ln -sf '${STUBS}/docker' '${BIN}/docker'" ;;
  *)
    if [[ -f "${FAKE}/old_source" ]]; then
      cat "${OLD_SOURCE_TGZ}"
    elif [[ -f "${FAKE}/alt_source" ]]; then
      cat "${ALT_SOURCE_TGZ}"
    else
      cat "${SOURCE_TGZ}"
    fi
    ;;
esac
EOF
rm -f "${BIN}/docker" # installed per test
