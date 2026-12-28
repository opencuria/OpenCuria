# Sourced by test-install.sh: what the installer downloads. A few releases, signed with
# a key made for this run, and the branches as GitHub serves them.
# Needs REPO_DIR and INSTALL_TEST_WORK.
# shellcheck shell=bash

digest() { printf '%s' "$1" | sha256sum | cut -c 1-64; } # digest TEXT

# make_source DIR: the parts of the repository that a release contains, into DIR.
make_source() {
  local limit
  mkdir -p "$1"
  (cd "${REPO_DIR}" && tar -cf - --exclude=.venv --exclude=.env --exclude=__pycache__ \
    --exclude='.*_cache' install.sh installer compose*.yml Caddyfile backend/systemd \
    push-proxy/{compose.yml,compose.colocated.yml,Caddyfile} \
    runner/{.env.example,requirements{-build,}.lock,systemd}) | tar -xf - -C "$1"
  # Limits that a test waits for. A worker and running builds need a few looks.
  sed -i -e 's/^WORKER_START_LIMIT=.*/WORKER_START_LIMIT=6/' -e 's/^PAUSE_LIMIT=.*/PAUSE_LIMIT=2/' \
    -e 's/^OLD_WORKER_LIMIT=.*/OLD_WORKER_LIMIT=2/' -e 's/old_workers_ended 60/old_workers_ended 2/' "$1/installer/worker.sh"
  sed -i -e 's/\${2:-300}/${2:-3}/' "$1/installer/containers.sh"
  sed -i -e 's/\${2:-60}/${2:-2}/' "$1/installer/gateway.sh"
  sed -i -e 's/wait_for_docker \(60\|180\)/wait_for_docker 2/' \
    -e 's/wait_for_databases \(180\|60\)/wait_for_databases 3/' "$1"/installer/*.sh
  sed -i -e 's/" 300 ||/" 3 ||/' -e 's/(uptime_s) + 300/(uptime_s) + 3/' "$1/installer/takeover.sh"
  sed -i -e 's/^RUNNER_BUILD_WAIT=[0-9]*/RUNNER_BUILD_WAIT=8/' -e 's/^RUNNER_CONNECT_WAIT=[0-9]*/RUNNER_CONNECT_WAIT=2/' \
    -e 's/^RUNNER_\(SETTLE\|SILENCE\|STOP_WAIT\)=[0-9]*/RUNNER_\1=2/' "$1/installer/runner-switch.sh"
  # shellcheck disable=SC2016
  for limit in RUNNER_{BUILD_WAIT=8,CONNECT_WAIT=2,SETTLE=2,SILENCE=2,STOP_WAIT=2} WORKER_START_LIMIT=6 PAUSE_LIMIT=2 OLD_WORKER_LIMIT=2 'old_workers_ended 2' '${2:-3}' 'wait_for_databases 3' '${2:-2}' 'wait_for_docker 2'; do
    grep -rqF -- "${limit}" "$1/installer" || { echo "The limit ${limit} has moved." >&2; exit 1; }
  done
}

# make_release VERSION [SED FILE]: a signed release, with SED applied to FILE.
make_release() {
  local version="$1" dir="${INSTALL_TEST_WORK}/www/v$1" name="opencuria-$1" tree
  tree="${INSTALL_TEST_WORK}/tree/${name}"
  mkdir -p "${dir}" "${INSTALL_TEST_WORK}/tree"
  cp -a "${INSTALL_TEST_WORK}/signed" "${tree}"
  [[ -z "${2:-}" ]] || sed -i -e "$2" "${tree}/$3"
  tar -czf "${dir}/${name}.tar.gz" -C "${INSTALL_TEST_WORK}/tree" "${name}"
  cat >"${dir}/release.json" <<EOF
{"schema": 1, "version": "${version}", "commit": "$(digest "${version}" | cut -c 1-40)",
 "images": {"backend": "ghcr.io/opencuria/backend@sha256:$(digest "backend ${version}")",
  "webapp": "ghcr.io/opencuria/webapp@sha256:$(digest "webapp ${version}")",
  "push-proxy": "ghcr.io/opencuria/push-proxy@sha256:$(digest "push-proxy ${version}")"},
 "files": {"${name}.tar.gz": {"sha256": "$(sha256sum <"${dir}/${name}.tar.gz" | cut -c 1-64)",
  "size": $(wc -c <"${dir}/${name}.tar.gz")}}}
EOF
  sign_release "${dir}/release.json"
}

sign_release() { # sign_release FILE [KEY]
  openssl pkeyutl -sign -inkey "${2:-${INSTALL_TEST_WORK}/release.key}" -rawin -in "$1" |
    base64 -w 0 >"$1.sig"
}

# make_archive TREE NAME: a branch as an archive of GitHub, which holds the commit.
make_archive() {
  mkdir -p "${INSTALL_TEST_WORK}/www/archive" "${INSTALL_TEST_WORK}/github"
  cp -a "${INSTALL_TEST_WORK}/$1" "${INSTALL_TEST_WORK}/github/OpenCuria-$2"
  tar --format=posix --pax-option="comment=$(digest "$2" | cut -c 1-40)" \
    -czf "${INSTALL_TEST_WORK}/www/archive/$2.tar.gz" -C "${INSTALL_TEST_WORK}/github" "OpenCuria-$2"
}

make_releases() {
  local digests=compose.yml key
  for key in release other; do
    openssl genpkey -algorithm ed25519 -out "${INSTALL_TEST_WORK}/${key}.key" 2>/dev/null
  done
  make_source "${INSTALL_TEST_WORK}/unsigned"
  cp -a "${INSTALL_TEST_WORK}/unsigned" "${INSTALL_TEST_WORK}/signed"
  mkdir "${INSTALL_TEST_WORK}/signed/release-keys"
  openssl pkey -in "${INSTALL_TEST_WORK}/release.key" -pubout \
    -out "${INSTALL_TEST_WORK}/signed/release-keys/test.pem"
  # What "curl | bash" runs: the script alone.
  mkdir "${INSTALL_TEST_WORK}/bootstrap"
  cp "${REPO_DIR}/install.sh" "${INSTALL_TEST_WORK}/bootstrap/"
  make_release 1.43
  make_release 1.44
  make_release 1.45
  make_release 1.46
  make_release 1.45-dev.7
  make_release 1.46-dev.1
  make_release 2.0
  # Other containers of the infrastructure.
  make_release 1.50 "s/\(caddy:2-alpine@sha256:\).*/\1$(digest caddy)/" "${digests}"
  make_release 1.51 "s/\(redis:7-alpine@sha256:\).*/\1$(digest redis)/" "${digests}"
  make_release 1.52 "s/postgres:16-alpine@sha256:.*/postgres:17-alpine@sha256:$(digest postgres)/" "${digests}"
  make_release 1.53 's/^SIDE_BY_SIDE_MEMORY_MB=.*/SIDE_BY_SIDE_MEMORY_MB=99999999/' installer/context.sh
  make_release 1.54 's/^http:.*:8080 {/INVALID &/' Caddyfile
  make_release 1.55 "s/\(caddy:2-alpine@sha256:\).*/\1$(digest caddy)/;s/\(redis:7-alpine@sha256:\).*/\1$(digest redis)/" "${digests}"
  make_release 1.56 "s/\(caddy:2-alpine@sha256:\).*/\1$(digest caddy)/;s/\(redis:7-alpine@sha256:\).*/\1$(digest redis)/;s/\(postgres:16-alpine@sha256:\).*/\1$(digest postgres)/" "${digests}"
  make_archive signed main
  make_archive signed dev
  make_archive unsigned unsigned
  make_archive unsigned next-commit
  # An installer that only reports how it was called.
  cp -a "${INSTALL_TEST_WORK}/signed" "${INSTALL_TEST_WORK}/reporting"
  cat >"${INSTALL_TEST_WORK}/reporting/install.sh" <<'EOF'
#!/usr/bin/env bash
printf 'release installer: %s\n' "$*"
printf 'release pid: %s\n' "$$"
rm -rf "${OPENCURIA_DOWNLOAD}"
EOF
  mv "${INSTALL_TEST_WORK}/signed" "${INSTALL_TEST_WORK}/kept"
  mv "${INSTALL_TEST_WORK}/reporting" "${INSTALL_TEST_WORK}/signed"
  make_release 1.60
  make_release 1.60-dev.1
  rm -rf "${INSTALL_TEST_WORK}/signed" "${INSTALL_TEST_WORK}/tree" "${INSTALL_TEST_WORK}/github"
  mv "${INSTALL_TEST_WORK}/kept" "${INSTALL_TEST_WORK}/signed"
}
