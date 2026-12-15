#!/usr/bin/env bash
# Exercises install.sh against stubbed Docker, libvirt, systemd, apt and curl.
# Runs in a private mount namespace with tmpfs over every host path the
# installer touches, so the host stays unchanged. Needs root:
#
#   sudo scripts/test-install.sh [TEST_NAME...]

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
INSTALLER="${REPO_DIR}/install.sh"
SANDBOX_DIRS=(/opt /var/lib /etc/systemd/system /etc/libvirt /root /run /srv)
MARKER=".install-test-sandbox"

if [[ -z "${INSTALL_TEST_SANDBOX:-}" ]]; then
  [[ "${EUID}" -eq 0 ]] || { echo "Run as root: it needs a private mount namespace." >&2; exit 1; }
  exec env INSTALL_TEST_SANDBOX=1 unshare --mount --propagation private "${BASH}" "$0" "$@"
fi

for dir in "${SANDBOX_DIRS[@]}"; do
  mkdir -p "${dir}"
  mount -t tmpfs tmpfs "${dir}"
  touch "${dir}/${MARKER}"
done

WORK="$(mktemp -d)"
trap 'rm -rf "${WORK}"' EXIT
export FAKE="/run/fake" STUBS="${WORK}/stubs" BIN="${WORK}/bin"
mkdir -p "${STUBS}" "${BIN}"

# -- source archive ---------------------------------------------------------------

# The installer re-runs the install.sh of the archive, here the one under test.
mkdir -p "${WORK}/src/OpenCuria-main/runner/systemd"
cp "${INSTALLER}" "${REPO_DIR}"/{compose.yml,compose.preview-ports.yml,Caddyfile} \
  "${WORK}/src/OpenCuria-main/"
cp "${REPO_DIR}/runner/.env.example" "${REPO_DIR}/runner/requirements.txt" \
  "${REPO_DIR}/runner/constraints.txt" "${WORK}/src/OpenCuria-main/runner/"
cp "${REPO_DIR}/runner/systemd/opencuria-runner.service" \
  "${WORK}/src/OpenCuria-main/runner/systemd/"
mkdir -p "${WORK}/src/OpenCuria-main/push-proxy"
cp "${REPO_DIR}"/push-proxy/{compose.yml,compose.colocated.yml,Caddyfile} \
  "${WORK}/src/OpenCuria-main/push-proxy/"
tar -czf "${WORK}/source.tar.gz" -C "${WORK}/src" OpenCuria-main
export SOURCE_TGZ="${WORK}/source.tar.gz"

# Another version whose installer only reports how it was called (FAKE/alt_source)
# and, like install.sh, removes the download it is handed.
mkdir -p "${WORK}/alt/OpenCuria-main"
cp -r "${WORK}/src/OpenCuria-main/runner" "${REPO_DIR}/compose.yml" "${WORK}/alt/OpenCuria-main/"
cat >"${WORK}/alt/OpenCuria-main/install.sh" <<'EOF'
#!/usr/bin/env bash
printf 'archive installer: %s\n' "$*"
printf 'archive source: %s\n' "${OPENCURIA_INSTALLER_SOURCE}"
printf 'archive pid: %s\n' "$$"
[[ "${OPENCURIA_INSTALLER_REMOVE_SOURCE:-}" != 1 ]] || rm -rf "${OPENCURIA_INSTALLER_SOURCE}"
EOF
cp -r "${WORK}/src/OpenCuria-main/push-proxy" "${WORK}/alt/OpenCuria-main/"
tar -czf "${WORK}/alt.tar.gz" -C "${WORK}/alt" OpenCuria-main
# The same from before installers removed their download (FAKE/old_source).
sed -i '/OPENCURIA_INSTALLER_REMOVE_SOURCE/d' "${WORK}/alt/OpenCuria-main/install.sh"
tar -czf "${WORK}/old.tar.gz" -C "${WORK}/alt" OpenCuria-main
export ALT_SOURCE_TGZ="${WORK}/alt.tar.gz" OLD_SOURCE_TGZ="${WORK}/old.tar.gz"

# Starts the installer the way sudo does and names the process it starts.
STARTER="${WORK}/start.sh"
printf '%s\n' '#!/usr/bin/env bash' 'printf "bootstrap pid: %s\n" "$$"' 'exec bash "$@"' \
  >"${STARTER}"
# Every temporary file of the installer goes here; a test must leave it empty.
INSTALL_TMP="${WORK}/tmp"
mkdir -p "${INSTALL_TMP}"

# shellcheck source=scripts/test-install-host.sh
source "${REPO_DIR}/scripts/test-install-host.sh"

# The installer sees host commands only through HOST_BIN, which leaves out every
# stubbed name: a test that removes a stub must not reach the host's real binary
# (GitHub runners ship Docker).
HOST_BIN="${WORK}/host-bin"
mkdir -p "${HOST_BIN}"
IFS=: read -ra host_path <<<"${PATH}"
for dir in "${host_path[@]}"; do
  for cmd in "${dir}"/*; do
    name="${cmd##*/}"
    [[ -f "${cmd}" && -x "${cmd}" ]] || continue
    [[ ! -e "${STUBS}/${name}" && ! -e "${HOST_BIN}/${name}" ]] || continue
    ln -s "${cmd}" "${HOST_BIN}/${name}"
  done
done
INSTALLER_PATH="${BIN}:${HOST_BIN}"


# shellcheck source=scripts/test-install-fixtures.sh
source "${REPO_DIR}/scripts/test-install-fixtures.sh"
# shellcheck source=scripts/test-install-lifecycle.sh
source "${REPO_DIR}/scripts/test-install-lifecycle.sh"
# shellcheck source=scripts/test-install-roles.sh
source "${REPO_DIR}/scripts/test-install-roles.sh"
# shellcheck source=scripts/test-install-proxy.sh
source "${REPO_DIR}/scripts/test-install-proxy.sh"
# shellcheck source=scripts/test-install-previews.sh
source "${REPO_DIR}/scripts/test-install-previews.sh"

# -- runner ------------------------------------------------------------------------

mapfile -t TESTS < <(declare -F | awk '{print $3}' | grep '^test_')
[[ $# -eq 0 ]] || TESTS=("$@")
for test in "${TESTS[@]}"; do
  CURRENT="${test}"
  reset_host
  : >"${FAKE}/calls"
  before="${FAILURES}"
  "${test}"
  leftovers="$(find "${INSTALL_TMP}" -mindepth 1 -maxdepth 1)"
  [[ -z "${leftovers}" ]] || fail "temporary files left behind: ${leftovers//$'\n'/ }"
  find "${INSTALL_TMP}" -mindepth 1 -maxdepth 1 -exec rm -rf {} +
  if [[ "${FAILURES}" -eq "${before}" ]]; then printf '  ok   %s\n' "${test}"; fi
done
printf '\n%s tests, %s failures\n' "${#TESTS[@]}" "${FAILURES}"
[[ "${FAILURES}" -eq 0 ]]
