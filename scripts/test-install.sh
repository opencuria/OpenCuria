#!/usr/bin/env bash
# Exercises install.sh against stubbed Docker, libvirt, systemd, apt and curl.
# Every worker runs in private mount and process namespaces with tmpfs over every
# host path the installer touches, so the host stays unchanged. Needs root:
#
#   sudo scripts/test-install.sh [TEST_NAME...]
#
# JOBS sets how many tests run at once (default: one per CPU). A test that crashes the
# installer at random moments prints them; SEED repeats them.

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SANDBOX_DIRS=(/opt /usr/local/sbin /var/lib /etc/systemd/system /etc/libvirt /root /run /srv)
MARKER=".install-test-sandbox"

load() { # load NAME: scripts/test-install-NAME.sh
  # shellcheck source=/dev/null
  source "${REPO_DIR}/scripts/test-install-$1.sh"
}

# -- every test, across the workers ----------------------------------------------------

if [[ -z "${INSTALL_TEST_WORK:-}" ]]; then
  [[ "${EUID}" -eq 0 ]] || { echo "Run as root: it needs private namespaces." >&2; exit 1; }
  INSTALL_TEST_WORK="$(mktemp -d)"
  export INSTALL_TEST_WORK SEED="${SEED:-${RANDOM}}"
  trap 'rm -rf "${INSTALL_TEST_WORK}"' EXIT
  mkdir "${INSTALL_TEST_WORK}/failed"
  load releases
  make_releases
  for name in lifecycle roles proxy previews trust update repair runner crash takeover; do load "${name}"; done
  if [[ $# -gt 0 ]]; then
    printf '%s\n' "$@"
  else
    declare -F | awk '$3 ~ /^test_/ && $3 !~ /^test_(failed_takeover|killed|runner_killed)$/ { print $3 }'
    takeover_tests
    crash_tests
    runner_crash_tests
  fi >"${INSTALL_TEST_WORK}/tests"
  : >"${INSTALL_TEST_WORK}/next"
  workers=()
  for ((i = 0; i < ${JOBS:-$(nproc)}; i++)); do
    unshare --mount --pid --fork --kill-child --mount-proc --propagation private "${BASH}" "$0" &
    workers+=("$!")
  done
  status=0
  for worker in "${workers[@]}"; do wait "${worker}" || status=1; done
  failed="$(find "${INSTALL_TEST_WORK}/failed" -type f | wc -l)"
  printf '\n%s tests, %s failed (SEED=%s)\n' \
    "$(wc -l <"${INSTALL_TEST_WORK}/tests")" "${failed}" "${SEED}"
  [[ "${status}" -eq 0 && "${failed}" -eq 0 ]]
  exit
fi

# -- a worker, the first process of its namespaces ----------------------------------------

[[ "$$" -eq 1 ]] || { echo "Start scripts/test-install.sh without INSTALL_TEST_WORK." >&2; exit 1; }
for dir in "${SANDBOX_DIRS[@]}"; do
  mkdir -p "${dir}"
  mount -t tmpfs tmpfs "${dir}"
  touch "${dir}/${MARKER}"
done
WORK="$(mktemp -d "${INSTALL_TEST_WORK}/worker.XXXXXX")"
export FAKE="/run/fake" STUBS="${WORK}/stubs" BIN="${WORK}/bin" RELEASES="${INSTALL_TEST_WORK}/www"
# Every temporary file of the installer goes here; a test must leave it empty.
INSTALL_TMP="${WORK}/tmp"
mkdir -p "${STUBS}" "${BIN}" "${INSTALL_TMP}" "${WORK}/saved"
INSTALLER="${INSTALL_TEST_WORK}/bootstrap/install.sh"

# Starts the installer the way sudo does and names the process it starts. Bash has a
# worker in the background ignore Ctrl-C, which a terminal does not.
STARTER="${WORK}/start.sh"
printf '%s\n' '#!/usr/bin/env bash' 'printf "bootstrap pid: %s\n" "$$"' \
  'exec env --default-signal=INT bash "$@"' >"${STARTER}"
load host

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

for name in releases fixtures lifecycle roles proxy previews trust update repair runner crash takeover; do
  load "${name}"
done

next_test() { # the next line of the common list
  flock "${INSTALL_TEST_WORK}/next" "${BASH}" -c '
    printf . >>"$1/next"
    sed -n "$(wc -c <"$1/next")p" "$1/tests"' _ "${INSTALL_TEST_WORK}"
}

aborted() { # a mistake in a test ends its worker
  [[ -n "${CURRENT:-}" ]] || return 0
  printf '%s  FAIL %s: it stopped halfway\n' "${REPORT:-}" "${CURRENT}"
  touch "${INSTALL_TEST_WORK}/failed/${CURRENT// /_}"
}
trap aborted EXIT

while :; do
  CURRENT="$(next_test)"
  [[ -n "${CURRENT}" ]] || break
  read -ra test <<<"${CURRENT}"
  reset_host
  FAILURES=0 REPORT="" started="${SECONDS}"
  if declare -F "${test[0]}" >/dev/null; then "${test[@]}"; else fail "no such test"; fi
  leftovers="$(find "${INSTALL_TMP}" -mindepth 1 -maxdepth 1)"
  [[ -z "${leftovers}" ]] || fail "temporary files left behind: ${leftovers//$'\n'/ }"
  find "${INSTALL_TMP}" -mindepth 1 -maxdepth 1 -exec rm -rf {} +
  if [[ "${FAILURES}" -eq 0 ]]; then
    printf '  ok   %s (%s s)\n' "${CURRENT}" "$((SECONDS - started))"
  else
    printf '%s' "${REPORT}"
    touch "${INSTALL_TEST_WORK}/failed/${CURRENT// /_}"
  fi
done
rm -rf "${WORK}"
