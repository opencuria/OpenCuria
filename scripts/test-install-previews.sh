# Sourced by test-install.sh: web previews on a domain or on ports.
# shellcheck shell=bash

# What every preview site does, without tabs and newlines: only code that pages
# load is compressed.
preview_directives() {
  printf '%s' '@code header_regexp Sec-Fetch-Dest ^(script|style|worker)$' \
    'encode @code zstd gzip' 'import backend'
}

test_previews_on_a_domain_get_certificates_on_demand() {
  run full --domain opencuria.example.com --admin-email admin@example.com \
    --admin-password correct-horse --preview-domain preview.opencuria.example.com -y
  expect_status 0
  expect_out "Web previews on <key>.preview.opencuria.example.com"
  expect_out "Previews need the DNS record *.preview.opencuria.example.com pointing here"
  [[ "$(env_of /opt/opencuria/.env PREVIEW_DOMAIN)" == preview.opencuria.example.com &&
    -z "$(env_of /opt/opencuria/.env PREVIEW_PORTS)" &&
    "$(env_of /opt/opencuria/.env COMPOSE_FILE)" == compose.yml:compose.public.yml:compose.https.yml ]] ||
    fail "preview domain not written"
  # Each preview host gets its certificate on its first visit, if the backend
  # knows it.
  grep -qF 'ask http://localhost:8000/api/v1/previews/tls/' /opt/opencuria/gateway/Caddyfile ||
    fail "Caddy does not ask the backend before it gets a certificate"
  [[ "$(sed -n '/^\*\.preview\.opencuria\.example\.com {$/,/^}$/p' /opt/opencuria/gateway/Caddyfile |
    tr -d '\t\n')" == '*.preview.opencuria.example.com {tls {on_demand}header Strict-Transport-Security "max-age=31536000"'"$(preview_directives)"'}' ]] ||
    fail "Caddy does not serve the preview domain with on-demand certificates"
  # Updates keep the previews.
  run update
  expect_status 0
  [[ "$(grep -cxF '*.preview.opencuria.example.com {' /opt/opencuria/gateway/Caddyfile)" -eq 1 ]] ||
    fail "update lost or duplicated the preview site"
  run uninstall -y
  expect_status 0
  expect_no_path /opt/opencuria
}

test_previews_on_plain_http_get_no_certificates() {
  # An IP address or a single label has no subdomains on its site: HTTPS only.
  run server --domain 203.0.113.7 --insecure-http --admin-email admin@example.com \
    --preview-domain previews.example.net -y
  expect_status 1
  expect_out "A preview domain outside 203.0.113.7 needs HTTPS"
  run server --domain opencuria --insecure-http --admin-email admin@example.com \
    --preview-domain preview.opencuria -y
  expect_status 1
  expect_out "A preview domain outside opencuria needs HTTPS"
  # A plain HTTP control plane on a domain serves its previews plain too.
  run server --domain 203.0.113.7 --insecure-http --admin-email admin@example.com -y
  expect_status 0
  sed -i 's|^PUBLIC_URL=.*|PUBLIC_URL=http://oc.example.lan|' /opt/opencuria/.env
  run update --preview-domain preview.oc.example.lan
  expect_status 0
  grep -qxF 'http://*.preview.oc.example.lan {' /opt/opencuria/gateway/Caddyfile ||
    fail "Caddy does not serve the preview domain over HTTP"
  ! sed -n '/^http:\/\/\*\.preview/,/^}$/p' /opt/opencuria/gateway/Caddyfile | grep -qF on_demand ||
    fail "plain HTTP previews ask for certificates"
}

test_previews_on_ports_publish_the_range() {
  run server --domain 203.0.113.7 --insecure-http --admin-email admin@example.com \
    --preview-ports 8100-8102 -y
  expect_status 0
  [[ "$(env_of /opt/opencuria/.env PREVIEW_PORTS)" == 8100-8102 ]] || fail "ports not written"
  [[ "$(env_of /opt/opencuria/.env COMPOSE_FILE)" == compose.yml:compose.public.yml:compose.preview-ports.yml ]] ||
    fail "the ports are not published"
  grep -qxF 'http://:8100, http://:8101, http://:8102 {' /opt/opencuria/gateway/Caddyfile ||
    fail "Caddy does not listen on every preview port"
  # Only what asks for a preview: under other names the backend serves its admin.
  local guard='@elsewhere not header_regexp Host (?i)^203\.0\.113\.7:(8100|8101|8102)$'
  [[ "$(sed -n '/^http:\/\/:8100/,/^}$/p' /opt/opencuria/gateway/Caddyfile | tail -n +2 |
    tr -d '\t\n')" == "${guard}respond @elsewhere 404$(preview_directives)}" ]] ||
    fail "Caddy does not hand the previews of the ports, and only them, to the backend"
  expect_out "Previews:  ports 8100-8102 of this host"
  # --no-previews turns them off again.
  run update --no-previews
  expect_status 0
  [[ -z "$(env_of /opt/opencuria/.env PREVIEW_PORTS)" &&
    "$(env_of /opt/opencuria/.env COMPOSE_FILE)" == compose.yml:compose.public.yml ]] ||
    fail "previews still on"
  ! grep -qF 'http://:8100' /opt/opencuria/gateway/Caddyfile || fail "Caddy still serves preview ports"
}

test_invalid_preview_settings_are_refused() {
  run server --domain 203.0.113.7 --insecure-http --admin-email admin@example.com \
    --preview-ports 7990-8010 -y
  expect_status 1
  expect_out "includes port 8000"
  run server --domain 203.0.113.7 --insecure-http --admin-email admin@example.com \
    --preview-ports 80-90 -y
  expect_status 1
  expect_out "Invalid --preview-ports 80-90"
  run server --domain oc.example.com --admin-email admin@example.com \
    --preview-domain p.oc.example.com --preview-ports 8100-8199 -y
  expect_status 1
  expect_out "not both"
  run runner --url https://cp.example.com --token abcdefghijklmnop1234 \
    --preview-ports 8100-8199 -y
  expect_status 1
  expect_out "Web previews belong to the control plane"
}

test_new_control_planes_ask_for_previews() {
  # Domain, plain HTTP consent, admin email, password, previews, confirmation.
  run_tty '203.0.113.7\nyes\nadmin@example.com\n\n8100-8105\n\n' server
  expect_status 0
  [[ "$(env_of /opt/opencuria/.env PREVIEW_PORTS)" == 8100-8105 ]] ||
    fail "the answer did not configure previews"
}
