# Sourced by test-install.sh: installations from before releases, one Compose project
# with fixed container names, move to releases or stay exactly as they were:
# LEGACY(single-compose-project).
# shellcheck shell=bash

UNVERSIONED_CONTAINERS=(opencuria_backend opencuria_webapp opencuria_execution opencuria-recovery-1)

# unversioned_server [LINE...]: a control plane as the installer from before releases left
# it, with more lines for its .env.
unversioned_server() {
  local volume
  mkdir -p /opt/opencuria
  cat >/opt/opencuria/.env <<'EOF'
OPENCURIA_TAG=latest
COMPOSE_PROFILES=proxy
PUBLIC_URL=https://opencuria.example.com
DJANGO_ALLOWED_HOSTS=opencuria.example.com,127.0.0.1
DJANGO_SECRET_KEY=unversioned-secret-key
DB_PASSWORD=unversioned-db-password
REDIS_PASSWORD=unversioned-redis-password
CREDENTIAL_ENCRYPTION_KEY=unversioned-encryption-key
PUSH_PROXY_URL=https://push.opencuria.dev
EOF
  if [[ $# -gt 0 ]]; then printf '%s\n' "$@" >>/opt/opencuria/.env; fi
  chmod 600 /opt/opencuria/.env
  printf 'name: opencuria\nservices:\n  backend:\n    image: ghcr.io/opencuria/backend:latest\n' \
    >/opt/opencuria/compose.yml
  printf '%s\n' '{$PUBLIC_URL} {' $'\treverse_proxy @backend backend:8000' $'\treverse_proxy webapp:80' '}' \
    >/opt/opencuria/Caddyfile
  touch /opt/opencuria/.bootstrapped
  for volume in pgdata redisdata backend-runtime caddy-data caddy-config; do
    printf opencuria >"${FAKE}/docker/volumes/opencuria_${volume}"
  done
  printf opencuria >"${FAKE}/docker/networks/opencuria_opencuria-net"
  printf opencuria >"${FAKE}/docker/networks/opencuria_edge"
  fake_docker add opencuria_db postgres:16-alpine opencuria db
  fake_docker add opencuria_redis redis:7-alpine opencuria redis
  fake_docker add opencuria_backend ghcr.io/opencuria/backend:latest opencuria backend 8000
  fake_docker add opencuria_execution ghcr.io/opencuria/backend:latest opencuria execution
  fake_docker add opencuria-recovery-1 ghcr.io/opencuria/backend:latest opencuria recovery
  fake_docker add opencuria_webapp ghcr.io/opencuria/webapp:latest opencuria webapp 8080
  cp -a /opt/opencuria /root/before
}

unversioned_proxy() { # unversioned_proxy [PORT...]: the bundled HTTPS proxy
  fake_docker add opencuria_proxy caddy:2-alpine opencuria proxy 80 443 "$@"
}

expect_taken_over() { # expect_taken_over VERSION
  expect_status 0
  expect_serving "$1"
  expect_active_worker "$1"
  expect_no_container '^opencuria(_|-)(backend|webapp|execution|recovery|proxy)'
  expect_container opencuria_gateway
  expect_no_path /opt/opencuria/Caddyfile
  # Configuration and data stay.
  grep -q '^DB_PASSWORD=unversioned-db-password$' /opt/opencuria/.env || fail "the password changed"
  grep -q '^CREDENTIAL_ENCRYPTION_KEY=unversioned-encryption-key$' /opt/opencuria/.env || fail "the key changed"
  expect_path "${FAKE}/docker/volumes/opencuria_pgdata"
  expect_no_path "${FAKE}/bootstrap"
}

# expect_untouched CONTAINER...: the old layout runs as if there had been no update.
expect_untouched() {
  local file name
  expect_serving unversioned
  for name in "${UNVERSIONED_CONTAINERS[@]}" opencuria_db opencuria_redis "$@"; do expect_container "${name}"; done
  expect_no_container '^opencuria(-1-43-|_gateway)'
  expect_no_path /opt/opencuria/active.json
  expect_no_path /opt/opencuria/releases
  expect_no_path /opt/opencuria/gateway
  for file in .env compose.yml Caddyfile; do
    cmp -s "/root/before/${file}" "/opt/opencuria/${file}" || fail "${file} changed"
  done
}

test_takeover_from_before_releases() {
  local pinned started stopped worker
  unversioned_server
  unversioned_proxy
  run status
  expect_status 0
  expect_out "Version        from before releases (latest); the next update moves to them"
  watch_outages
  : >"${FAKE}/calls"
  run update
  expect_out "Update to 1.43; configuration and data are kept"
  expect_out "The first update to a release restarts the web app and API once; later ones do not"
  expect_out "Backing up the database"
  expect_no_out "Your changes in"
  expect_taken_over 1.43
  compgen -G '/opt/opencuria/backups/*-unversioned-1.43.dump' >/dev/null || fail "no backup"
  # The old proxy names its own containers before others answer to the same names.
  pinned="$(grep -n 'opencuria_proxy caddy reload' "${FAKE}/calls" | head -n 1 | cut -d: -f1)"
  started="$(grep -nF 'compose[opencuria-1-43] up -d --no-deps backend' "${FAKE}/calls" | head -n 1 | cut -d: -f1)"
  [[ "${pinned:-9999}" -lt "${started}" ]] || fail "the old proxy was not prepared"
  # A worker from before releases never works beside another one.
  stopped="$(grep -n 'docker container stop.*opencuria_execution' "${FAKE}/calls" | head -n 1 | cut -d: -f1)"
  worker="$(grep -nF 'compose[opencuria-1-43] up -d --no-deps execution' "${FAKE}/calls" | cut -d: -f1)"
  [[ "${stopped:-9999}" -lt "${worker}" ]] || fail "two workers at once"
  # The old recovery takes 20 seconds to stop: nobody waits for it without the web app.
  stopped="$(grep -n 'docker container stop.*opencuria-recovery-1' "${FAKE}/calls" | head -n 1 | cut -d: -f1)"
  [[ "${stopped:-9999}" -lt "$(grep -n 'docker container stop.*opencuria_proxy' "${FAKE}/calls" | cut -d: -f1)" ]] ||
    fail "the old recovery stops together with the web app"
  # Only the change of the ports' owner and new databases interrupt anything.
  if grep -vE '^container (stop -t 20|start opencuria_gateway|exec opencuria_(gateway|db|redis)|exec opencuria-1-43-backend-1|ls|inspect)|^compose |^image |^info' "${FAKE}/outages"; then
    fail "unexpected interruptions"
  fi
  pointer main 1.44
  rm "${FAKE}/outages"
  run update
  expect_status 0
  expect_serving 1.44
  expect_no_outage
}

test_takeover_behind_the_admins_own_proxy() {
  unversioned_server COMPOSE_PROFILES= COMPOSE_FILE=compose.yml:compose.own.yml BACKEND_PORT=127.0.0.5:8000
  touch /opt/opencuria/compose.own.yml
  run update
  expect_out "Your changes in compose.own.yml no longer apply after this update"
  expect_taken_over 1.43
  expect_path /opt/opencuria/compose.own.yml
  [[ "$(env_of /opt/opencuria/.env COMPOSE_FILE)" == compose.yml ]] ||
    fail "COMPOSE_FILE names $(env_of /opt/opencuria/.env COMPOSE_FILE)"
  [[ "$(fake_docker container port opencuria_gateway | tr '\n' ' ')" != *443* ]] || fail "the gateway holds port 443"
}

test_takeover_passes_through_the_stops() {
  unversioned_server
  unversioned_proxy
  touch /opt/opencuria/compose.override.yml # which Compose reads by itself
  pointer main 1.46 '["1.44"]'
  run update
  expect_out "Your changes in compose.override.yml no longer apply after this update"
  expect_out "On the way to 1.46 this installation passes through 1.44 first"
  expect_taken_over 1.46
}

test_takeover_keeps_web_previews() {
  unversioned_server PREVIEW_PORTS=8100-8102 COMPOSE_FILE=compose.yml:compose.preview-ports.yml
  unversioned_proxy 8100 8101 8102
  run update
  expect_taken_over 1.43
  [[ "$(env_of /opt/opencuria/.env COMPOSE_FILE)" == compose.yml:compose.public.yml:compose.https.yml:compose.preview-ports.yml ]] ||
    fail "COMPOSE_FILE names $(env_of /opt/opencuria/.env COMPOSE_FILE)"
  fake_docker container port opencuria_gateway | grep -q 8102 || fail "the previews are gone"
  grep -q 'https://opencuria.example.com:8100' /opt/opencuria/gateway/Caddyfile || fail "no preview sites"
}

test_takeover_with_runner_and_push_proxy() {
  install_full_with_proxy
  # Back to the old layout below the same runner and push proxy.
  fake_docker container rm -f opencuria-1-43-{backend,webapp,execution,recovery}-1 opencuria_{gateway,db,redis}
  rm -rf /opt/opencuria/{releases,active.json,gateway,update,compose*.yml,.env} "${FAKE}"/docker/{active-worker,worker-ranks}
  rm -f "${FAKE}/bootstrap"
  unversioned_server PUSH_PROXY_URL=https://push.example.com
  unversioned_proxy
  run update
  expect_taken_over 1.43
  expect_proxy_colocated
  [[ "$(cat "${FAKE}/systemd/opencuria-runner")" == active ]] || fail "the runner does not run"
}

test_takeover_from_a_branch_without_releases() {
  touch "${FAKE}/unsigned"
  unversioned_server
  unversioned_proxy
  run update
  expect_status 0
  [[ "$(fake_docker serving)" == src-* ]] || fail "$(fake_docker serving) serves"
  expect_no_container '^opencuria_(backend|proxy)$'
}

test_takeover_starts_stopped_databases_first() {
  unversioned_server
  unversioned_proxy
  fake_docker container stop opencuria_db opencuria_redis opencuria_backend
  run update
  expect_taken_over 1.43
}

# test_failed_takeover STEP WHAT [LINE...]: something breaks, and the old layout goes on.
test_failed_takeover() {
  unversioned_server
  unversioned_proxy
  breaks "${@:2}"
  watch_outages
  run update
  expect_status 1
  expect_out "The update failed in step \"$1\""
  expect_out "The installed version keeps running; the update was taken back."
  expect_untouched opencuria_proxy
  [[ "$1" == switch ]] || expect_no_outage
  # Nothing in the way: the same update goes through.
  rm -f "${FAKE}"/fail/*
  run update
  expect_taken_over 1.43
}

takeover_tests() { # one line per failure
  printf 'test_failed_takeover %s\n' "prepare pull" "backup backup" "migrate migrate ProgrammingError" \
    "start crash-backend 1.43" "start webapp 1.43" "worker crash-execution 1.43" \
    "switch gateway" "switch start gateway"
}

test_uninstall_from_before_releases() {
  unversioned_server
  unversioned_proxy
  run uninstall -y
  expect_status 0
  expect_no_path /opt/opencuria
  expect_count "${FAKE}/docker/containers" 1
  expect_count "${FAKE}/docker/volumes" 1
  expect_foreign_intact
}
