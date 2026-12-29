# Sourced by install.sh: the options that install.sh passes on, checked strictly.
# shellcheck shell=bash

DOMAIN=""
DOMAIN_SET=0
ADMIN_EMAIL=""
ADMIN_PASSWORD=""
PASSWORD_GENERATED=0
BACKEND_URL=""
RUNNER_TOKEN=""
INSECURE_HTTP=0 # --insecure-http: plain HTTP control plane or runner connection
PROXY=0 # --proxy: also the push proxy (full, server) or only it (proxy)
PROXY_DOMAIN=""
APNS_KEY_FILE=""
APNS_KEY_ID=""
APNS_TEAM_ID=""
FCM_KEY_FILE=""
PUSH_APP_IDS=""
PREVIEW_DOMAIN="" # --preview-domain: previews on <key>.<domain>
PREVIEW_PORTS=""  # --preview-ports: previews on ports of the control plane's host
PREVIEW_SET=0     # one of them (or --no-previews) was passed
GUARD=0           # --guard: resume only once the installer that started it is gone

read_options() {
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --domain) DOMAIN="${2?--domain needs a value}" DOMAIN_SET=1; shift ;;
      --admin-email) ADMIN_EMAIL="${2?--admin-email needs a value}"; shift ;;
      --admin-password) ADMIN_PASSWORD="${2?--admin-password needs a value}"; shift ;;
      --url) BACKEND_URL="${2?--url needs a value}"; shift ;;
      --token) RUNNER_TOKEN="${2?--token needs a value}"; shift ;;
      --insecure-http) INSECURE_HTTP=1 ;;
      --proxy) PROXY=1 ;;
      # The push proxy's settings imply --proxy.
      --proxy-domain) PROXY_DOMAIN="${2?--proxy-domain needs a value}" PROXY=1; shift ;;
      --apns-key) APNS_KEY_FILE="${2?--apns-key needs a value}" PROXY=1; shift ;;
      --apns-key-id) APNS_KEY_ID="${2?--apns-key-id needs a value}" PROXY=1; shift ;;
      --apns-team-id) APNS_TEAM_ID="${2?--apns-team-id needs a value}" PROXY=1; shift ;;
      --fcm-key) FCM_KEY_FILE="${2?--fcm-key needs a value}" PROXY=1; shift ;;
      --push-app-ids) PUSH_APP_IDS="${2?--push-app-ids needs a value}" PROXY=1; shift ;;
      --preview-domain) PREVIEW_DOMAIN="${2?--preview-domain needs a value}" PREVIEW_SET=1; shift ;;
      --preview-ports) PREVIEW_PORTS="${2?--preview-ports needs a value}" PREVIEW_SET=1; shift ;;
      --no-previews) PREVIEW_DOMAIN="" PREVIEW_PORTS="" PREVIEW_SET=1 ;;
      --guard) GUARD=1 ;;
      *) die "Unknown argument: $1 (see --help)" ;;
    esac
    shift
  done
  if [[ "${ACTION}" == proxy ]]; then PROXY=1; fi
  if [[ "${PROXY}" -eq 1 && ( "${ACTION}" == runner || "${ACTION}" == runner-update || "${ACTION}" == uninstall ) ]]; then
    die "--proxy adds the push proxy to full, server or update; the proxy action installs it on its own."
  fi
  if [[ -n "${PREVIEW_DOMAIN}" && -n "${PREVIEW_PORTS}" ]]; then
    die "Pass --preview-domain or --preview-ports, not both."
  fi
}
