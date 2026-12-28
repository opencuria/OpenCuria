# Sourced by test-install.sh: the push proxy alone, next to a control plane,
# in the wizard, on update and on uninstall.
# shellcheck shell=bash

test_wizard_hides_the_push_proxy_without_flag() {
  run_tty '9\n'
  expect_status 1
  expect_out "3) Runner only"
  expect_no_out "4)"
  if grep -qi push <<<"${OUT}"; then fail "the wizard mentions the push proxy"; fi
  run --help
  expect_out "--proxy"
}

test_wizard_with_proxy_offers_proxy_choices() {
  run_tty '9\n' --proxy
  expect_status 1
  expect_out "1) Everything: control plane, push proxy and a runner, wired together"
  expect_out "2) Control plane and push proxy"
  expect_out "3) Runner only"
  expect_out "4) Push proxy only"
}

test_full_install_with_proxy() {
  install_full_with_proxy
  expect_fully_installed
  expect_proxy_colocated
  expect_out "Push proxy: https://push.example.com"
  [[ "$(env_of "${PUSH_ENV}" PUSH_PROXY_DOMAIN)" == push.example.com ]] || fail "domain not written"
  [[ "$(env_of "${PUSH_ENV}" APNS_KEY_ID)" == KEYID12345 ]] || fail "key ID not taken from the file name"
  [[ "$(env_of "${PUSH_ENV}" APNS_TEAM_ID)" == TEAM123456 ]] || fail "team ID not written"
  [[ "$(env_of "${PUSH_ENV}" APNS_APP_IDS)" == com.opencuria.mobile,com.opencuria.mobile.dev ]] ||
    fail "the published app's IDs are not the default"
  [[ -z "$(env_of "${PUSH_ENV}" FCM_SERVICE_ACCOUNT_FILE)" ]] || fail "FCM set up without a key"
  [[ "$(base64 -d "${HANDLE_KEYS}" | wc -c)" -eq 64 ]] || fail "the handle key is not 64 random bytes"
  [[ "$(stat -c '%a %u' "${HANDLE_KEYS}")" == "600 10001" ]] ||
    fail "the handle key is not private to the proxy's user"
  ! grep -q HANDLE "${PUSH_ENV}" || fail "push proxy .env holds the handle key"
  [[ "$(stat -c '%a %u' "${PUSH_ENV}")" == "600 0" ]] || fail "push proxy .env is not private"
  [[ "$(stat -c '%a %u' /opt/opencuria/push-proxy/secrets)" == "700 10001" ]] ||
    fail "secrets/ is not private to the proxy's user"
  [[ "$(stat -c '%a %u' /opt/opencuria/push-proxy/secrets/apns.p8)" == "600 10001" ]] ||
    fail "the APNs key is not private to the proxy's user"
  cmp -s "${APNS_KEY}" /opt/opencuria/push-proxy/secrets/apns.p8 || fail "APNs key not copied"
  [[ "$(env_of /opt/opencuria/.env PUSH_PROXY_URL)" == https://push.example.com ]] ||
    fail "the control plane does not send through its push proxy"
}

test_wizard_server_with_proxy() {
  make_push_keys
  # Choice, domain, admin email, password, web previews (none), push domain,
  # APNs key, key ID, team ID, Firebase key, app IDs, confirmation.
  run_tty "2\noc.example.com\nadmin@example.com\n\n\npush.example.com\n${APNS_KEY}\n\nTEAM123456\n${FCM_KEY}\n\n\n" --proxy
  expect_status 0
  expect_out "Push proxy in /opt/opencuria/push-proxy: https://push.example.com, for iOS and Android apps com.opencuria.mobile,com.opencuria.mobile.dev"
  expect_out "The control plane serves the push proxy's domain and sends mobile push through it"
  expect_out "The push proxy needs DNS for push.example.com pointing here"
  expect_out "Apps use it when built with PUSH_PROXY_URL=https://push.example.com"
  expect_no_path /opt/opencuria/runner
  expect_proxy_colocated
  [[ "$(env_of "${PUSH_ENV}" FCM_APP_IDS)" == com.opencuria.mobile,com.opencuria.mobile.dev ]] ||
    fail "FCM app IDs missing"
  [[ "$(stat -c '%a %u' /opt/opencuria/push-proxy/secrets/firebase.json)" == "600 10001" ]] ||
    fail "the Firebase key is not private to the proxy's user"
  grep -q -- "--no-runner" "${FAKE}/bootstrap" || fail "server bootstrap registered a runner"
}

test_proxy_only_lifecycle() {
  make_push_keys
  run proxy --proxy-domain https://Push.Example.com/ --fcm-key "${FCM_KEY}" -y
  expect_status 0
  expect_out "OpenCuria is ready."
  expect_out "Push proxy: https://push.example.com"
  expect_no_out "Web app:"
  expect_no_out "Build an image"
  expect_not_called "apt-get"
  expect_no_path /opt/opencuria/.env
  expect_no_path /opt/opencuria/runner
  [[ "$(env_of "${PUSH_ENV}" COMPOSE_FILE)" == compose.yml &&
    "$(env_of "${PUSH_ENV}" COMPOSE_PROFILES)" == tls ]] || fail "no HTTPS proxy of its own"
  [[ "$(env_of "${PUSH_ENV}" PUSH_PROXY_DOMAIN)" == push.example.com ]] || fail "domain not normalized"
  [[ -z "$(env_of "${PUSH_ENV}" APNS_TEAM_ID)" ]] || fail "APNs set up without a key"
  expect_path "${FAKE}/docker/containers/opencuria_push_caddy"
  local key
  key="$(cat "${HANDLE_KEYS}")"
  : >"${FAKE}/calls"
  run_tty '1\n\n'
  expect_status 0
  expect_out "Push proxy     https://push.example.com (2 of 2 containers running)"
  expect_no_out "Control plane  "
  expect_out "OpenCuria 1.43 is installed."
  expect_called "compose[opencuria-push] up"
  expect_not_called "compose[opencuria] "
  [[ "$(cat "${HANDLE_KEYS}")" == "${key}" ]] || fail "update replaced the handle key"
  run uninstall -y
  expect_status 0
  expect_out "Push proxy: 2 containers, 2 volumes"
  expect_out "Removing the push proxy"
  expect_no_out "delete it under Settings > Runners"
  expect_uninstalled
}

test_update_refuses_a_proxy_without_its_handle_key() {
  make_push_keys
  run proxy --proxy-domain push.example.com --fcm-key "${FCM_KEY}" -y
  rm "${HANDLE_KEYS}"
  : >"${FAKE}/calls"
  run update
  expect_status 1
  expect_out "secrets/handle_keys is missing. Restore it from your backup"
  expect_not_called "compose[opencuria-push] up"
}

test_update_keeps_a_proxy_behind_the_admins_reverse_proxy() {
  make_push_keys
  run proxy --proxy-domain push.example.com --fcm-key "${FCM_KEY}" -y
  sed -i 's/^COMPOSE_PROFILES=.*/COMPOSE_PROFILES=/' "${PUSH_ENV}"
  rm -f "${FAKE}/docker/containers/opencuria_push_caddy"
  run update
  expect_status 0
  [[ -z "$(env_of "${PUSH_ENV}" COMPOSE_PROFILES)" ]] ||
    fail "update brought back the push proxy's own HTTPS proxy"
  expect_no_path "${FAKE}/docker/containers/opencuria_push_caddy"
}

test_proxy_next_to_a_control_plane_without_its_caddy() {
  run server --domain oc.example.com --admin-email admin@example.com \
    --admin-password correct-horse -y
  # The admin runs their own reverse proxy: no public site, no ports 80 and 443.
  sed -i '/^COMPOSE_PROFILES=/d' /opt/opencuria/.env
  make_push_keys
  run update --proxy --proxy-domain push.example.com --fcm-key "${FCM_KEY}"
  expect_status 0
  expect_no_out "The control plane serves the push proxy's domain"
  expect_out "Your reverse proxy must forward https://push.example.com to 127.0.0.1:8090."
  [[ "$(env_of "${PUSH_ENV}" COMPOSE_FILE)" == compose.yml &&
    -z "$(env_of "${PUSH_ENV}" COMPOSE_PROFILES)" ]] ||
    fail "the push proxy is not left to the admin's reverse proxy"
  expect_path "${FAKE}/docker/containers/opencuria_push_proxy"
  expect_no_path "${FAKE}/docker/containers/opencuria_push_caddy"
  ! grep -qE 'example.com|:443' /opt/opencuria/gateway/Caddyfile || fail "the gateway serves a public site"
  ! grep -q '"443"' "${FAKE}/docker/containers/opencuria_gateway" || fail "the gateway holds port 443"
  [[ "$(env_of /opt/opencuria/.env PUSH_PROXY_URL)" == https://push.example.com ]] ||
    fail "the control plane does not send through its push proxy"
}

test_proxy_only_refuses_busy_ports() {
  local port
  make_push_keys
  for port in 80 443; do
    echo "${port}" >"${FAKE}/port_busy"
    run proxy --proxy-domain push.example.com --fcm-key "${FCM_KEY}" -y
    expect_status 1
    expect_out "Port ${port} is already in use. Free it, or run the push proxy behind your own reverse proxy"
  done
}

test_proxy_brings_https_to_a_control_plane_without_it() {
  run server --domain 203.0.113.7 --insecure-http --admin-email admin@example.com -y
  expect_status 0
  make_push_keys
  echo 443 >"${FAKE}/port_busy"
  run update --proxy --proxy-domain push.example.com --fcm-key "${FCM_KEY}"
  expect_status 1
  expect_out "Something else on this host listens on port 443, which the control plane needs."
  expect_no_path "${PUSH_ENV}"
  rm "${FAKE}/port_busy"
  run update --proxy --proxy-domain push.example.com --fcm-key "${FCM_KEY}"
  expect_status 0
  [[ "$(env_of /opt/opencuria/.env COMPOSE_FILE)" == compose.yml:compose.public.yml:compose.https.yml &&
    "$(fake_docker container port opencuria_gateway)" == *443* ]] || fail "the gateway serves no HTTPS"
}

test_update_updates_an_installed_proxy() {
  install_full_with_proxy
  local key secrets=/opt/opencuria/push-proxy/secrets
  key="$(cat "${HANDLE_KEYS}")"
  # A key replaced by hand, as root and world-readable.
  install -m 644 "${APNS_KEY}" "${secrets}/apns.p8"
  run update --dev
  expect_status 0
  [[ "$(stat -c '%a %u %g' "${secrets}/apns.p8")" == "600 10001 10001" ]] ||
    fail "update did not make the APNs key private to the proxy's user"
  expect_out "Push proxy in /opt/opencuria/push-proxy: https://push.example.com"
  expect_called "compose[opencuria-push] up"
  [[ "$(env_of "${PUSH_ENV}" PUSH_PROXY_TAG)" == dev ]] || fail "push proxy not on dev"
  [[ "$(cat "${HANDLE_KEYS}")" == "${key}" ]] || fail "update replaced the handle key"
  expect_proxy_colocated
  expect_no_path "${FAKE}/caddy_reloads" # unchanged Caddyfile
  run update --proxy-domain other.example.com
  expect_status 0
  expect_out "Push proxy options are ignored for an existing push proxy"
  [[ "$(env_of "${PUSH_ENV}" PUSH_PROXY_DOMAIN)" == push.example.com ]] || fail "domain changed"
}

test_update_with_proxy_adds_it_to_the_control_plane() {
  install_full
  make_push_keys
  run_tty '9\n' --proxy
  expect_out "1) Update to version 1.43 again (applies a changed .env, repairs) and add the push proxy"
  run_command update --proxy --proxy-domain push.example.com --fcm-key "${FCM_KEY}"
  expect_status 0
  expect_out "Push proxy in /opt/opencuria/push-proxy: https://push.example.com, for Android apps"
  expect_proxy_colocated
  expect_path "${FAKE}/caddy_reloads"
  [[ "$(env_of /opt/opencuria/.env PUSH_PROXY_URL)" == https://push.example.com ]] ||
    fail "the control plane does not send through its push proxy"
  expect_fully_installed
  expect_path /var/lib/opencuria/disks/1111.qcow2
}

test_proxy_action_on_a_control_plane_updates_both() {
  run server --domain oc.example.com --admin-email admin@example.com -y
  make_push_keys
  run proxy --proxy-domain push.example.com --fcm-key "${FCM_KEY}" -y
  expect_status 0
  expect_out "The control plane on this host serves the push proxy; updating it as well."
  expect_proxy_colocated
  expect_path "${FAKE}/caddy_reloads"
}

test_server_takes_over_a_standalone_proxy() {
  make_push_keys
  run proxy --proxy-domain push.example.com --fcm-key "${FCM_KEY}" -y
  run server --domain oc.example.com --admin-email admin@example.com -y
  expect_status 0
  expect_out "Handing ports 80/443 of the push proxy to the control plane"
  expect_proxy_colocated
  [[ "$(env_of /opt/opencuria/.env PUSH_PROXY_URL)" == https://push.example.com ]] ||
    fail "the new control plane does not send through the push proxy on its host"
}

test_proxy_settings_are_validated() {
  make_push_keys
  run proxy --proxy-domain push.example.com -y
  expect_status 1
  expect_out "needs an APNs key (--apns-key) and/or a Firebase service account (--fcm-key)"
  run proxy --proxy-domain 203.0.113.9 --fcm-key "${FCM_KEY}" -y
  expect_status 1
  expect_out "The push proxy needs its own domain name (--proxy-domain)"
  run server --domain oc.example.com --admin-email admin@example.com \
    --proxy-domain oc.example.com --fcm-key "${FCM_KEY}" -y
  expect_status 1
  expect_out "needs its own domain, not the control plane's (oc.example.com)"
  run proxy --proxy-domain push.example.com --apns-key "${FCM_KEY}" --apns-team-id TEAM123456 -y
  expect_status 1
  expect_out "is not an APNs auth key (.p8)"
  run proxy --proxy-domain push.example.com --apns-key "${APNS_KEY}" -y
  expect_status 1
  expect_out "A valid Apple team ID (10 characters) is required (--apns-team-id)."
  run proxy --proxy-domain push.example.com --fcm-key "${APNS_KEY}" -y
  expect_status 1
  expect_out "is not a Firebase service account"
  run proxy --proxy-domain push.example.com --fcm-key "${FCM_KEY}" --push-app-ids 'a b;c' -y
  expect_status 1
  expect_out "Invalid app IDs"
  expect_no_path /opt/opencuria
}

test_runner_refuses_the_proxy() {
  run runner --proxy --url https://cp.example.com --token abcdefghijklmnop1234 -y
  expect_status 1
  expect_out "--proxy adds the push proxy to full, server or update"
  run runner --url https://cp.example.com --token abcdefghijklmnop1234 -y
  run update --proxy -y
  expect_status 1
  expect_out "This host runs a runner only"
  expect_no_path /opt/opencuria/push-proxy
}

test_push_proxy_failure_shows_its_log() {
  make_push_keys
  breaks push
  run proxy --proxy-domain push.example.com --fcm-key "${FCM_KEY}" -y
  expect_status 1
  expect_out "ConfigError: APNS_PRIVATE_KEY_FILE"
  expect_out "The push proxy did not become healthy (log above)."
}

push_image() { printf 'ghcr.io/opencuria/push-proxy@sha256:%s' "$(digest "push-proxy $1")"; }

expect_push_proxy() { # expect_push_proxy VERSION: runs, and its files belong together
  grep -rqsF "$(push_image "$1")" "${FAKE}/docker/containers/opencuria_push_proxy" ||
    fail "the push proxy is not that of $1"
  [[ "$(env_of "${PUSH_ENV}" PUSH_PROXY_IMAGE)" == "$(push_image "$1")" ]] || fail "its .env names another image"
  expect_no_path /opt/opencuria/update/push
}

call_of() { grep -nF -m 1 -- "$1" "${FAKE}/calls" | cut -d: -f1; } # call_of TEXT: number of the first call

test_new_push_proxy_that_does_not_work_is_taken_back() {
  install_full_with_proxy
  pointer main 1.44
  breaks push "$(push_image 1.44)"
  : >"${FAKE}/calls"
  run update
  expect_status 4
  expect_out "OpenCuria 1.44 serves, but not everything worked: push:"
  expect_out "the previous one runs again"
  expect_serving 1.44
  expect_push_proxy 1.43
  expect_runner 1.44
  # Downloaded while the previous one runs: only its restart is an interruption.
  [[ "$(call_of "docker pull")" -gt 0 && "$(call_of "docker pull")" -lt "$(call_of "compose[opencuria-push] up")" ]] ||
    fail "the push proxy had to stop before its image was there"
  rm "${FAKE}/fail/push"
  run update
  expect_status 0
  expect_push_proxy 1.44
}

# The control plane has the ports by then, so the previous proxy comes back behind it.
test_standalone_proxy_comes_back_behind_the_control_plane() {
  make_push_keys
  run proxy --proxy-domain push.example.com --fcm-key "${FCM_KEY}" -y
  pointer main 1.44
  breaks push "$(push_image 1.44)"
  run server --domain oc.example.com --admin-email admin@example.com -y
  expect_status 4
  expect_out "the previous one runs again"
  expect_serving 1.44
  expect_push_proxy 1.43
  expect_proxy_colocated
  rm "${FAKE}/fail/push"
  run update
  expect_status 0
  expect_push_proxy 1.44
  expect_proxy_colocated
}

# The first try has already written the layout that the second one finds.
test_standalone_proxy_comes_back_after_a_crash() {
  make_push_keys
  run proxy --proxy-domain push.example.com --fcm-key "${FCM_KEY}" -y
  pointer main 1.44
  breaks push "$(push_image 1.44)"
  echo "SIGKILL up -d --remove-orphans" >"${FAKE}/kill_at"
  run server --domain oc.example.com --admin-email admin@example.com -y
  wait_for_installers
  expect_no_path "${FAKE}/kill_at"
  expect_serving 1.44
  expect_push_proxy 1.43
  expect_proxy_colocated
}

# What cp writes is on disk only after a sync, a file that is renamed into place at once.
test_push_proxy_comes_back_after_a_power_failure() {
  local file
  make_push_keys
  run proxy --proxy-domain push.example.com --fcm-key "${FCM_KEY}" -y
  pointer main 1.44
  breaks push "$(push_image 1.44)"
  replace_command cp <<EOF
[[ "\${*: -1}" != */update/push.partial/ ]] || basename "\${*: -2:1}" >>"${FAKE}/unwritten"
exec "${HOST_BIN}/cp" "\$@"
EOF
  replace_command sync <<EOF
[[ \$# -gt 0 ]] || rm -f "${FAKE}/unwritten"
exec "${STUBS}/sync" "\$@"
EOF
  echo "POWER up -d --remove-orphans" >"${FAKE}/kill_at"
  run update
  expect_no_path "${FAKE}/kill_at"
  if [[ -f "${FAKE}/unwritten" ]]; then
    while read -r file; do : >"/opt/opencuria/update/push/${file}"; done <"${FAKE}/unwritten"
  fi
  boot
  wait_for_installers
  expect_push_proxy 1.43
  expect_container opencuria_push_proxy
  [[ "$(env_of "${PUSH_ENV}" PUSH_PROXY_DOMAIN)" == push.example.com ]] || fail "its settings are gone"
  rm "${FAKE}/fail/push"
  run update
  expect_status 0
  expect_push_proxy 1.44
}

test_push_proxy_alone_is_taken_back() {
  make_push_keys
  run proxy --proxy-domain push.example.com --fcm-key "${FCM_KEY}" -y
  expect_status 0
  pointer main 1.44
  breaks push "$(push_image 1.44)"
  run update
  [[ "${STATUS}" -ne 0 ]] || fail "it says that all is well"
  expect_out "the previous one runs again"
  expect_push_proxy 1.43
  rm "${FAKE}/fail/push"
  run update
  expect_status 0
  expect_push_proxy 1.44
}

test_uninstall_removes_the_colocated_proxy() {
  install_full_with_proxy
  add_workspace 1111 running
  run uninstall --yes
  expect_status 0
  expect_out "Push proxy: 1 container, 0 volumes"
  expect_out "Removing the control plane and the push proxy"
  expect_uninstalled
}

test_installer_of_target_version_gets_the_proxy_settings() {
  pointer dev 1.60-dev.1
  run proxy --dev --proxy-domain push.example.com --fcm-key "${FCM_KEY}" -y
  expect_status 0
  expect_out "release installer: proxy --dev --proxy-domain push.example.com --fcm-key ${FCM_KEY} -y"
}
