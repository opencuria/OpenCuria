# Sourced by test-install.sh: stub commands of the fake host (Docker, libvirt,
# systemd, apt, curl and process tools). State lives below ${FAKE}; every call
# is appended to ${FAKE}/calls, and files in ${FAKE}/fail make things go wrong. The host
# shares its network with the real one, so what changes that must be a stub.
# Needs STUBS, BIN, WORK, REPO_DIR and RELEASES.
# shellcheck shell=bash

stub() { cat >"${STUBS}/$1"; chmod +x "${STUBS}/$1"; } # reset_host puts them into BIN

# The fake Docker knows Compose projects, labels and replaced workers, which takes more
# than Bash: a Python process of this worker (fake_docker/).
start_fake_docker() {
  rm -f "${WORK}/docker.port"
  PYTHONPATH="${REPO_DIR}/scripts" PYTHONPYCACHEPREFIX="${INSTALL_TEST_WORK}/pycache" \
    python3 -S -P -c 'import sys; from fake_docker.server import serve; serve(sys.argv[1])' \
    "${WORK}/docker.port" &
  disown # Bash reports the end of its jobs
  while [[ ! -f "${WORK}/docker.port" ]]; do sleep 0.02; done
}

# The parts of a request end with \1, its lists have \2 behind every item and \3 ends it.
# It goes out in one write: Nagle's algorithm would hold a second one back for 40 ms.
stub docker <<EOF
#!/usr/bin/env bash
input="" LC_ALL=C
[[ " \$* " != *" exec -i "* ]] || input="\$(cat)"
printf -v arguments '%s\2' "\$@"
exec 3<>"/dev/tcp/127.0.0.1/\$(<"${WORK}/docker.port")" || exit 125
if [[ "\$1" == compose ]]; then # the only one that reads the environment
  printf '%s\1%s\1%s\1%s\1\3' "\${PWD}" "\${input}" "\$(env -0 | tr '\0' '\2')" "\${arguments}" |
    dd obs=1M status=none >&3
else
  printf '%s\1%s\1\1%s\1\3' "\${PWD}" "\${input}" "\${arguments}" >&3
fi
read -r status printed failed <&3 || exit 137
[[ "\${printed}" -eq 0 ]] || head -c "\${printed}" <&3
[[ "\${failed}" -eq 0 ]] || head -c "\${failed}" <&3 >&2
exit "\${status}"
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
  nwfilter-dumpxml) [[ -f "${S}/filters/${name}" ]] ;;
  nwfilter-undefine)
    ! names "${S}/domains" | grep -q ^opencuria-workspace- || { echo "error: nwfilter is in use" >&2; exit 1; }
    rm "${S}/filters/${name}"
    ;;
  *) echo "unexpected virsh ${cmd}" >&2; exit 2 ;;
esac
EOF

stub nft <<'EOF'
#!/usr/bin/env bash
echo "nft $*" >>"${FAKE}/calls"
table="${FAKE}/nft/$3 $4"
case "$1 $2" in
  "list table") [[ -f "${table}" ]] ;;
  "delete table") rm "${table}" ;;
  *) echo "unexpected nft $*" >&2; exit 2 ;;
esac
EOF

stub systemctl <<'EOF'
#!/usr/bin/env bash
S="${FAKE}/systemd"
mkdir -p "${S}"
echo "systemctl $*" >>"${FAKE}/calls"
# ${FAKE}/kill_systemctl: SIGNAL before|after CALL. With kill_systemctl_later, the next one.
died() {
  local signal when call
  [[ -f "${FAKE}/kill_systemctl" ]] || return 0
  read -r signal when call <"${FAKE}/kill_systemctl"
  [[ "${when}" == "$1" && "${call}" == "${full_call}" ]] || return 0
  if [[ -f "${FAKE}/kill_systemctl_later" ]]; then
    rm "${FAKE}/kill_systemctl_later"
    return 0
  fi
  rm "${FAKE}/kill_systemctl"
  [[ "${signal}" != POWER ]] || kill -KILL -1
  read -r pid _ </opt/opencuria/update/lock
  kill -KILL "${pid}"
}
full_call="$*"
died before
trap 'died after' EXIT
cmd="$1"
shift
now=0 quiet=0 units=()
if [[ "${cmd}" == show && "$4" == opencuria-runner-update ]]; then
  cat "${FAKE}/updater_restarts" 2>/dev/null || echo 0
  exit
elif [[ "${cmd}" == show ]]; then # show -p PROPERTY --value opencuria-runner
  exec "${BIN}/fake-runner" show "$2"
fi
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
    opencuria-update-resume)
      stop "$1"
      read -ra command <<<"$(sed -n 's/^ExecStart=//p' "/etc/systemd/system/$1.service")"
      env -i PATH="${PATH}" TMPDIR="${TMPDIR}" FAKE="${FAKE}" STUBS="${STUBS}" BIN="${BIN}" RELEASES="${RELEASES}" \
        setsid "${BIN}/supervise" "${command[@]}" </dev/null >"${FAKE}/unit.log" 2>&1 9>&- 3>&- &
      echo $! >"${S}/$1.pid"
      ;;
    docker)
      [[ ! -f "${FAKE}/docker_broken" ]] ||
        { echo "Job for docker.service failed because the control process exited with error code." >&2; return 1; }
      touch "${FAKE}/docker/up"
      # It forgets the containers it lost whose files are gone.
      for file in "${FAKE}"/docker/lost/*; do
        [[ -e "/var/lib/docker/containers/${file##*/}" ]] || rm -f "${file}"
      done
      ;;
    libvirtd) touch "${FAKE}/libvirt/up" ;;
    opencuria-runner)
      [[ -e "${unit_file}" ]] || { echo "Unit opencuria-runner.service not found." >&2; return 5; }
      [[ "$(readlink "${unit_file}")" != /dev/null ]] ||
        { echo "Unit opencuria-runner.service is masked." >&2; return 1; }
      "${BIN}/fake-runner" start
      ;;
  esac
  echo active >"${S}/$1"
}
stop() {
  case "$1" in
    opencuria-update-resume)
      while [[ -f "${S}/$1.pid" ]] && kill -TERM -- "-$(cat "${S}/$1.pid")" 2>/dev/null; do sleep 1; done
      rm -f "${S}/$1.pid"
      ;;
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
  disable)
    for u in "${units[@]}"; do
      rm -f "${S}/${u}.enabled"
      [[ "${now}" -eq 0 ]] || stop "${u}"
    done
    ;;
  is-active)
    state="$(cat "${S}/${units[0]}" 2>/dev/null || echo inactive)"
    [[ "${quiet}" -eq 1 ]] || echo "${state}"
    [[ "${state}" == active ]] || rc=3
    ;;
  is-system-running) cat "${FAKE}/system_state" 2>/dev/null || echo running ;;
  daemon-reload) [[ ! -f "${FAKE}/daemon_reload_fails" ]] || rc=1 ;;
  reset-failed | cat | unmask) ;;
  *) echo "unexpected systemctl ${cmd}" >&2; rc=2 ;;
esac
exit "${rc}"
EOF

# A unit that starts again as its file says, up to a limit. unit.log is its journal.
stub supervise <<'EOF'
#!/usr/bin/env bash
trap : TERM
unit=/etc/systemd/system/opencuria-update-resume.service
restart="$(sed -n 's/^Restart=//p' "${unit}")" environment="$(sed -n 's/^EnvironmentFile=-//p' "${unit}")"
if [[ -f "${environment}" ]]; then set -a && . "${environment}" && set +a; fi
for _ in {1..10}; do
  status=0
  "$@" || status=$?
  echo "exit ${status}"
  [[ "${status}" -gt 128 || "${status}" -gt 0 && "${restart}" == on-failure ]] || break
  /bin/sleep 0.2
done
EOF

# The runner as systemd sees it. It lives as long as somebody asks: every "show" is a
# moment in its life. ${FAKE}/fail/runner names versions (or "all") and in its last word
# what is wrong with them: silent, crashing, short-lived or a reason why the control plane
# refuses them. ${FAKE}/builds: image builds that still run, one fewer at every moment.
stub fake-runner <<'EOF'
#!/usr/bin/env bash
S="${FAKE}/systemd"
value() { cat "${S}/runner.$1" 2>/dev/null || echo 0; }
dir="$(sed -n 's/^WorkingDirectory=//p' /etc/systemd/system/opencuria-runner.service 2>/dev/null)"
if [[ "$1" == start ]]; then
  echo "runner starts ${dir}" >>"${FAKE}/calls"
  echo "$(($(value pid) + 1000))" >"${S}/runner.pid"
  date -u '+%a %Y-%m-%d %H:%M:%S UTC' >"${S}/runner.started"
  echo 0 >"${S}/runner.restarts"
  echo 0 >"${S}/runner.moments"
fi
[[ "$(cat "${S}/opencuria-runner" 2>/dev/null)" == active || "$1" == start ]] || { echo 0; exit 0; }
version="$(cat "${dir}/VERSION" 2>/dev/null)" connected=true fault="" refused=""
faults="$(cat "${FAKE}/fail/runner" 2>/dev/null)"
if [[ " ${faults% *} " == *" ${version} "* || " ${faults% *} " == *" all "* ]]; then fault="${faults##* }"; fi
moments="$(($(value moments) + 1))"
echo "${moments}" >"${S}/runner.moments"
case "${fault}" in
  "") ;;
  silent) version="" ;;
  crashing) connected=false; ((moments % 3)) || crashed=1 ;;
  short-lived) ((moments % 6)) || crashed=1 ;;
  *) connected=false refused=", \"error\": \"${fault}\"" ;;
esac
if [[ -n "${crashed:-}" ]]; then
  echo "$(($(value pid) + 1))" >"${S}/runner.pid"
  echo "$(($(value restarts) + 1))" >"${S}/runner.restarts"
  connected=false
fi
control="$(sed -n 's/^RUNNER_STATE_DIR=//p' "${dir}/.env" 2>/dev/null | tail -n 1)"
control="${control:-/var/lib/opencuria-runner}/control"
builds="$(cat "${FAKE}/builds" 2>/dev/null || echo 0)" ready=false
if [[ "${builds}" -gt 0 ]]; then
  [[ ! -e "${control}/drain" || -f "${FAKE}/builds_stay" ]] || echo "$((builds - 1))" >"${FAKE}/builds"
elif [[ -e "${control}/drain" ]]; then
  ready=true
fi
if [[ -n "${version}" ]]; then # one from before releases tells nothing
  mkdir -p "${control}"
  printf '{"schema": 1, "version": "%s", "pid": %s, "connected": %s, "builds": %s, "ready_to_stop": %s, "at": "%s"%s}\n' \
    "${version}" "$(value pid)" "${connected}" "${builds}" "${ready}" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
    "${refused}" >"${control}/status.json"
fi
case "$2" in
  MainPID) value pid ;;
  NRestarts) value restarts ;;
  ExecMainStartTimestamp) value started ;;
esac
EOF

stub journalctl <<'EOF'
#!/usr/bin/env bash
cat "${FAKE}/journal" 2>/dev/null || true
EOF

stub apt-get <<'EOF'
#!/usr/bin/env bash
echo "apt-get $*" >>"${FAKE}/calls"
[[ ! -f "${FAKE}/apt_fails" ]] || { echo "E: Unable to locate package" >&2; exit 100; }
[[ "$*" != *" install "* ]] || touch "${FAKE}/packages"
EOF

stub dpkg-query <<'EOF'
#!/usr/bin/env bash
[[ ! -f "${FAKE}/packages" ]] || printf installed
EOF

stub ss <<'EOF'
#!/usr/bin/env bash
# port_busy holds the port that another program of the host listens on.
busy="$(cat "${FAKE}/port_busy" 2>/dev/null)"
[[ -z "${busy}" || ( "$*" == *sport* && "$*" != *":${busy} "* ) ]] ||
  echo "LISTEN 0 4096 127.0.0.2:${busy} 0.0.0.0:*"
[[ "$*" != *sport* ]] || exit 0
docker ports 2>/dev/null | sed 's/.*/LISTEN 0 4096 0.0.0.0:& 0.0.0.0:*/'
EOF

stub pgrep <<'EOF'
#!/usr/bin/env bash
[[ -f "${FAKE}/manual_runner" ]] || exit 1
[[ "$*" != *"runner(s/"* ]] || [[ /opt/opencuria/runners/1.43/.venv/bin/python =~ ${!#} ]] || exit 1
[[ "$1" != -af ]] || echo "4242 /opt/opencuria/runners/1.43/.venv/bin/python -m src"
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

# Releases and branches come from RELEASES, pointers from the test; ports 8000 and 8080
# answer as long as a release serves there.
stub curl <<'EOF'
#!/usr/bin/env bash
echo "curl $*" >>"${FAKE}/calls"
url="" output="" previous=""
for a in "$@"; do
  [[ "${a}" != http*://* ]] || url="${a}"
  [[ "${previous}" != -o ]] || output="${a}"
  previous="${a}"
done
# A proxy knows nothing of what listens on this host.
if [[ "${url}" == http://127.0.0.1:* && -n "${http_proxy:-}" && "$*" != *--noproxy* && ",${no_proxy:-}," != *,127.0.0.1,* ]]; then
  echo "curl: (22) The requested URL returned error: 503" >&2
  exit 22
fi
missing() { # curl -f -w '%{http_code}'
  echo "curl: (22) The requested URL returned error: ${1:-404}" >&2
  printf '%s' "${1:-404}"
  exit 22
}
file=""
version() { # version VERSION: as curl -w '\n%{http_code}' shows it, nothing: no such endpoint
  if [[ -n "$1" ]]; then
    printf '{"version": "%s", "major": %s}\n200' "$1" "${1%%.*}"
  else
    printf '{"detail": "Not Found"}\n404'
  fi
}
case "${url}" in
  http://127.0.0.1:8000/api/v1/version/) version "$(docker serving)"; exit ;;
  */api/v1/version/)
    [[ ! -f "${FAKE}/fail/backend" ]] || { echo "curl: (7) Failed to connect" >&2; exit 7; }
    version "$(cat "${FAKE}/control_plane")"
    exit
    ;;
  http://127.0.0.1:8000/api/v1/auth/login/) cat >/dev/null; docker answers 127.0.0.1:8000; exit ;;
  http://127.0.0.1:* | "http://[::1]:"*) url="${url#*://}"; docker answers "${url%%/*}"; exit ;;
  */api/v1/health/)
    [[ ! -f "${FAKE}/fail/backend" ]] || { echo "curl: (7) Failed to connect" >&2; exit 7; }
    exit 0
    ;;
  https://get.docker.com) echo "ln -sf '${STUBS}/docker' '${BIN}/docker'"; exit 0 ;;
  https://mirror.example.com/pointers/* | https://raw.githubusercontent.com/opencuria/OpenCuria/releases/*)
    [[ ! -f "${FAKE}/fail/pointers" ]] || missing 503
    file="${FAKE}/pointers/${url##*/}"
    ;;
  https://github.com/opencuria/OpenCuria/releases/download/*) file="${RELEASES}/${url#*/download/}" ;;
  https://github.com/opencuria/OpenCuria/archive/*)
    file="${RELEASES}/archive/${url##*/}"
    [[ ! -f "${FAKE}/unsigned" ]] || file="${RELEASES}/archive/unsigned.tar.gz"
    ;;
esac
[[ ! -f "${FAKE}/fail/download" ]] || { echo "curl: (6) Could not resolve host" >&2; exit 6; }
[[ -f "${FAKE}/www/${url##*/}" ]] && file="${FAKE}/www/${url##*/}" # replaced by the test
[[ -f "${file}" ]] || missing
cp "${file}" "${output}"
printf 200
EOF

# "sync FILE" and "sync DIRECTORY" frame every rename, so the journal can be told apart
# before and after it changed. ${FAKE}/kill_journal: SIGNAL STEP STATE before|after, or
# SIGNAL write NAME before the file NAME is renamed into place.
stub sync <<'EOF'
#!/usr/bin/env bash
[[ -f "${FAKE}/kill_journal" ]] || exit 0
read -r signal step state when <"${FAKE}/kill_journal"
case "$1" in
  */"${state}".new.*) [[ "${step}" == write ]] || exit 0 ;;
  */update/journal.json.new.*) [[ "${when}" == before ]] || exit 0; journal="$1" ;;
  */update) [[ "${when}" == after ]] || exit 0; journal="$1/journal.json" ;;
  *) exit 0 ;;
esac
if [[ "${step}" == write ]]; then
  [[ -z "${journal:-}" ]] || exit 0
elif [[ "${step}" == closed ]]; then
  [[ ! -f "${journal}" && -f "${1}/last.json" ]] || exit 0
else
  grep -q "\"step\": \"${step}\"" "${journal}" && grep -q "\"state\": \"${state}\"" "${journal}" || exit 0
fi 2>/dev/null
rm "${FAKE}/kill_journal"
if [[ "${signal}" == POWER ]]; then
  kill -KILL -1
else
  read -r pid _ </opt/opencuria/update/lock
  # A terminal sends its signals to the whole process group.
  [[ "${signal}" != GROUP-* ]] || pid="-$(ps -o pgid= -p "${pid}" | tr -d ' ')"
  kill "-${signal#GROUP-}" -- "${pid}"
fi
EOF

stub nsenter <<'EOF'
#!/usr/bin/env bash
echo "nsenter $*" >>"${FAKE}/calls"
EOF

stub df <<'EOF'
#!/usr/bin/env bash
printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\n/dev/vda1 1 1 %s 1%% /\n' \
  "$(($(cat "${FAKE}/free_mb" 2>/dev/null || echo 100000) * 1024))"
EOF

# Waiting is real only as far as the installer's own limits.
stub sleep <<EOF
#!/usr/bin/env bash
exec "$(command -v sleep)" 0.05
EOF
