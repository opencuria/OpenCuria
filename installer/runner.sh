# Sourced by install.sh: the runner's versions on this host and what they need
# (runner-switch.sh starts them).
# shellcheck shell=bash

# Docker sets the iptables FORWARD policy to DROP. libvirt's nftables backend
# cannot override that verdict, which cuts workspace VMs off the network.
pin_libvirt_firewall_backend() {
  local conf="${LIBVIRT_NETWORK_CONF}"
  [[ -f "${conf}" ]] && grep -q firewall_backend "${conf}" || return 1
  grep -Eq '^[[:space:]]*firewall_backend[[:space:]]*=' "${conf}" && return 1
  printf '\n%s\nfirewall_backend = "iptables"\n' "${LIBVIRT_PIN_COMMENT}" >>"${conf}"
}

# Remove the pin (and the blank line before it) that pin_libvirt_firewall_backend added.
unpin_libvirt_firewall_backend() {
  local conf="${LIBVIRT_NETWORK_CONF}" tmp
  [[ -f "${conf}" ]] && grep -qxF "${LIBVIRT_PIN_COMMENT}" "${conf}" || return 0
  tmp="$(mktemp)"
  awk -v mark="${LIBVIRT_PIN_COMMENT}" '
    skip && /^firewall_backend = "iptables"$/ { skip = 0; next }
    { skip = 0 }
    $0 == mark { held = ""; skip = 1; next }
    /^$/ { held = held $0 "\n"; next }
    { printf "%s", held; held = ""; print }
    END { printf "%s", held }
  ' "${conf}" >"${tmp}"
  cat "${tmp}" >"${conf}"
  rm -f "${tmp}"
}

apt_get() {
  # needrestart would otherwise restart services such as Docker mid-install.
  DEBIAN_FRONTEND=noninteractive NEEDRESTART_SUSPEND=1 \
    apt-get -o DPkg::Lock::Timeout=300 "$@"
}

# -- layout ------------------------------------------------------------------------
#
#   runners/<release>/      a version of the runner with its own Python packages, .env
#                           and release-keys/; .ready is written last
#   runner -> runners/<release>
#
# The unit names the directory of the version, not the link: a running process never
# loads a module of another version.

active_runner() { # the directory below runners/ that is in use, or nothing
  local link
  link="$(readlink "${INSTALL_DIR}/runner" 2>/dev/null)" || return 0
  [[ "${link}" != runners/?* ]] || printf '%s' "${link#runners/}"
}

runner_ready() { # runner_ready NAME: complete, and its Python packages still load
  local dir="${RUNNERS_DIR}/$1"
  [[ -f "${dir}/.ready" ]] && runner_starts "${dir}"
}

runner_starts() { # runner_starts DIR: loads everything the runner needs, and ends
  (cd "$1" && timeout 120 .venv/bin/python -m src --help) >/dev/null 2>&1
}

# runner_release: the release of the runner on this host; "unversioned" for the layout
# from before releases, nothing without a runner.
runner_release() {
  local name
  name="$(active_runner)"
  [[ -n "${name}" || ! -d "${INSTALL_DIR}/runner" ]] || name=unversioned
  printf '%s' "${name%.b}"
}

point_runner() { # point_runner NAME: the link, in one atomic step
  ln -sfn "runners/$1" "${INSTALL_DIR}/runner.next"
  mv -fT "${INSTALL_DIR}/runner.next" "${INSTALL_DIR}/runner"
  flush "${INSTALL_DIR}"
}

# LEGACY(runner-directory): before releases, runner/ was the only version. Its process
# goes on through the link.
adopt_runner_directory() {
  local dir="${INSTALL_DIR}/runner"
  [[ ! -L "${dir}" ]] || return 0
  if [[ -d "${dir}" ]]; then
    install -d -m 755 "${RUNNERS_DIR}"
    rm -rf "${RUNNERS_DIR}/unversioned"
    mv "${dir}" "${RUNNERS_DIR}/unversioned"
  fi
  [[ ! -d "${RUNNERS_DIR}/unversioned" ]] || point_runner unversioned
}

# recover_runner: a link that a crash left out, or a swap of directories by an installer
# from before releases.
recover_runner() {
  local dir="${INSTALL_DIR}/runner" name
  [[ ! -d "${dir}" ]] || return 0
  name="$(sed -n 's|^WorkingDirectory=.*/runners/||p' "${RUNNER_UNIT}" 2>/dev/null | tail -n 1)" || name=""
  if [[ -n "${name}" && -f "${RUNNERS_DIR}/${name}/.env" ]]; then
    point_runner "${name}"
  elif [[ -f "${RUNNERS_DIR}/unversioned/.env" ]]; then # LEGACY(runner-directory)
    point_runner unversioned
  elif [[ -f "${dir}.new/.env" ]]; then
    mv "${dir}.new" "${dir}"
  elif [[ -d "${dir}.old" ]]; then
    mv "${dir}.old" "${dir}"
  else
    return 0
  fi
  info "Restored ${dir} after an interrupted update"
}

# prune_runners: every version but the one in use.
prune_runners() {
  local active dir
  active="$(active_runner)"
  if [[ -z "${active}" ]] && grep -qs '^WorkingDirectory=.*/runners/' "${RUNNER_UNIT}"; then
    return 0 # the link is missing: recover_runner
  fi
  for dir in "${RUNNERS_DIR}"/*; do
    [[ ! -d "${dir}" || "${dir##*/}" == "${active}" ]] || remove_tree "${dir}"
  done
  [[ ! -d "${RUNNERS_DIR}" ]] || rmdir --ignore-fail-on-non-empty "${RUNNERS_DIR}"
  rm -f "${INSTALL_DIR}/runner.next"
  [[ -z "${active}" ]] || rm -rf "${INSTALL_DIR}"/runner.{new,old} # LEGACY(runner-directory)
}

# -- a new version -------------------------------------------------------------------

RUNNER_PACKAGES=(qemu-system-x86 qemu-utils libvirt-daemon-system libvirt-clients genisoimage
  ovmf swtpm-tools iptables nftables openssh-client build-essential pkg-config
  libvirt-dev python3-dev python3-venv)

# Only what is missing: updating the packages of the host is not the installer's
# business, and an unreachable mirror does not stop an update.
install_runner_packages() {
  local package missing=() python_ok
  for package in "${RUNNER_PACKAGES[@]}"; do
    [[ "$(dpkg-query -W -f '${db:Status-Status}' "${package}" 2>/dev/null)" == installed ]] ||
      missing+=("${package}")
  done
  if [[ "${#missing[@]}" -gt 0 ]]; then
    step "Installing QEMU/KVM and build dependencies"
    apt_get update -qq || die "apt-get update failed (see the output above)."
    apt_get install -y -qq "${missing[@]}" >/dev/null ||
      die "Installing the QEMU/KVM packages failed (see the output above)."
  fi
  python_ok="$(python3 -c 'import sys; print(int(sys.version_info >= (3, 10)))')"
  [[ "${python_ok}" == "1" ]] || die "The runner needs Python 3.10 or newer."
}

# check_runner_storage: an update replaces the directory of the runner's version; data
# that settings put into it would be gone with it.
check_runner_storage() {
  local key path dir="${INSTALL_DIR}/runner"
  for key in "${RUNNER_PATH_KEYS[@]}"; do
    path="$(env_value "${dir}/.env" "${key}")"
    [[ -n "${path}" && ( "${path}" != [/~]* || "${path}" == "${dir}"/* || "${path}" == "${RUNNERS_DIR}"/* ) ]] ||
      continue
    die "${key} in ${dir}/.env names a place inside the runner's own directory (${path}), which an update replaces. Stop the runner, move the data to ${STATE_DIR} or ${DATA_DIR} and correct the setting. Nothing was changed."
  done
}

# runner_prepare ID: everything that can fail before the running runner is touched (part
# of the step "prepare"): the packages of the host and the version complete in runners/.
runner_prepare() {
  local id="$1" name="$1" active staged="${UPDATE_DIR}/runner" key
  check_runner_storage
  install_runner_packages
  active="$(active_runner)"
  if ! runner_ready "${name}"; then
    # The version in use is damaged: its replacement gets a directory of its own.
    if [[ "${name}" == "${active}" ]]; then
      name="${id}.b"
    elif [[ "${active}" == "${id}.b" ]] && runner_ready "${active}"; then
      name="${active}"
    fi
    if [[ "${name}" != "${active}" ]]; then build_runner "${id}" "${RUNNERS_DIR}/${name}"; fi
  fi
  rm -rf "${staged}"
  install -d -m 700 "${staged}"
  # What this run sets in the runner's .env; the installer finishes with it after a crash.
  {
    printf '%s=%s\n' RUNNER_BACKEND_URL "${BACKEND_URL}" \
      RUNNER_ALLOW_INSECURE_BACKEND "${RUNNER_INSECURE}" RUNNER_API_TOKEN "${RUNNER_TOKEN}" \
      OPENCURIA_TAG "$(channel_name)" # the installer's, not the runner's
    # The runner gets its next release from where this one came from.
    for key in OPENCURIA_RELEASE_POINTERS OPENCURIA_RELEASE_FILES; do
      [[ -z "${!key:-}" ]] || printf '%s=%s\n' "${key}" "${!key}"
    done
  } | replace_file "${staged}/settings" 600
  printf '%s\n' "${name}" | replace_file "${staged}/next" 600
}

build_runner() { # build_runner ID DIR
  local id="$1" dir="$2" old="${INSTALL_DIR}/runner/.venv"
  step "Building the runner"
  install -d -m 755 "${RUNNERS_DIR}"
  remove_tree "${dir}"
  cp -a "${RELEASES_DIR}/${id}/runner" "${dir}"
  rm -rf "${dir}/.venv" "${dir}/.env"
  chmod 755 "${dir}"
  release_value "${id}" version >"${dir}/VERSION"
  # What the runner trusts when it fetches its next version by itself.
  [[ ! -d "${RELEASES_DIR}/${id}/release-keys" ]] ||
    cp -a "${RELEASES_DIR}/${id}/release-keys" "${dir}/release-keys"
  # The installed packages save most of the downloads, if they still fit this host.
  if ! "${old}/bin/python" -m pip --version >/dev/null 2>&1 ||
    ! cp -a --reflink=auto "${old}" "${dir}/.venv" || ! install_runner_requirements "${dir}"; then
    rm -rf "${dir}/.venv"
    python3 -m venv "${dir}/.venv" || die "Creating the runner's Python environment failed."
    if ! install_runner_requirements "${dir}"; then
      (($(free_mb "${dir}") >= 100)) || die "Installing the runner's Python packages failed: the disk is full."
      die "Installing the runner's Python packages failed (see the output above)."
    fi
  fi
  if ! runner_starts "${dir}"; then
    (cd "${dir}" && .venv/bin/python -m src --help 2>&1 | tail -n 5) || true
    die "The new runner does not start on this host (see the output above)."
  fi
  sync
  printf '%s\n' "${id}" | replace_file "${dir}/.ready" 644
}

install_runner_requirements() { # install_runner_requirements DIR
  local key value pip=("$1/.venv/bin/python" -m pip install --quiet
    --disable-pip-version-check --require-hashes)
  # A host behind a proxy names it in the runner's .env; an update that the runner
  # starts sees no other environment.
  for key in HTTPS_PROXY https_proxy HTTP_PROXY http_proxy NO_PROXY no_proxy PIP_INDEX_URL; do
    value="$(env_value "${INSTALL_DIR}/runner/.env" "${key}")"
    [[ -n "${!key:-}" || -z "${value}" ]] || export "${key}=${value}"
  done
  # Exactly the packages the release names, each checked by its hash. pip would fetch
  # what builds libvirt-python unchecked, so that is installed the same way before.
  timeout -k 10 1800 "${pip[@]}" -r "$1/requirements-build.lock" &&
    timeout -k 10 1800 "${pip[@]}" --no-build-isolation -r "$1/requirements.lock"
}

runner_resume_settings() { # what the options said, for an installer that goes on after a crash
  local file="${UPDATE_DIR}/runner/settings"
  with_runner || return 0
  [[ -f "${file}" ]] || file="${INSTALL_DIR}/runner/.env"
  BACKEND_URL="$(env_value "${file}" RUNNER_BACKEND_URL)"
}

# -- the version of the control plane --------------------------------------------------------

# check_runner_target: a runner may be older than its control plane, never newer: only
# the control plane knows how to talk to both. Sets RUNNER_TOO_NEW to the reason.
check_runner_target() {
  local target="$1" version
  RUNNER_TOO_NEW=""
  valid_version "${target}" || return 0 # a development build
  version="$(control_plane_version "${BACKEND_URL}")" || return 1
  if [[ -z "${version}" ]]; then
    RUNNER_TOO_NEW="the control plane at ${BACKEND_URL} is older than the first release"
  elif valid_version "${version}" && version_less "${version}" "${target}"; then
    RUNNER_TOO_NEW="the control plane at ${BACKEND_URL} runs ${version}"
  fi
}
