#!/bin/bash
# The workspace's one shared Chrome: a fixed profile and DevTools on loopback
# only, so the user, Playwright and Computer Use drive the same browser and
# keep its logins. The runner installs it on every desktop start, so existing
# images get it too: `opencuria-browser --install` (root) points the Chrome
# commands, desktop entries and dock at it and writes the Chrome policy.
# `--ensure` starts it in the background unless DevTools already answers;
# other arguments open them in the running instance or start it.
set -eu

profile=/workspace/.opencuria/browser
port=39222
policy=/etc/opt/chrome/policies/managed/opencuria.json
self=/usr/local/bin/opencuria-browser

real_browser() {
    for candidate in /opt/google/chrome/google-chrome /usr/bin/chromium \
        /usr/lib/chromium/chromium; do
        if [ -x "$candidate" ]; then
            printf '%s\n' "$candidate"
            return 0
        fi
    done
    echo "No supported browser binary found" >&2
    return 1
}

answering() {
    (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null
}

install() {
    for name in google-chrome google-chrome-stable opencuria-desktop-browser; do
        printf '#!/bin/sh\nexec %s "$@"\n' "$self" >"/usr/local/bin/$name"
        chmod 755 "/usr/local/bin/$name"
    done
    mkdir -p /usr/local/share/applications
    cat >/usr/local/share/applications/google-chrome.desktop <<'DESKTOP_ENTRY'
[Desktop Entry]
Type=Application
Name=Google Chrome
Comment=Shared workspace browser
Exec=/usr/local/bin/opencuria-browser %U
Icon=google-chrome
Terminal=false
Categories=Network;WebBrowser;
MimeType=text/html;x-scheme-handler/http;x-scheme-handler/https;
StartupNotify=true
StartupWMClass=Google-chrome
DESKTOP_ENTRY
    mkdir -p "${policy%/*}"
    # First-run, sign-in and search engine prompts block agents and users;
    # the password manager would offer to keep what browser_login filled.
    # Restoring the last session keeps session cookies, so logins survive
    # the desktop (and with it the browser) stopping.
    cat >"$policy" <<'CHROME_POLICY'
{
  "RestoreOnStartup": 1,
  "PasswordManagerEnabled": false,
  "PasswordLeakDetectionEnabled": false,
  "AutofillAddressEnabled": false,
  "AutofillCreditCardEnabled": false,
  "BrowserSignin": 0,
  "SyncDisabled": true,
  "DefaultBrowserSettingEnabled": false,
  "MetricsReportingEnabled": false,
  "PromotionsEnabled": false,
  "PrivacySandboxPromptEnabled": false,
  "CommandLineFlagSecurityWarningsEnabled": false,
  "DefaultSearchProviderEnabled": true,
  "DefaultSearchProviderName": "Google",
  "DefaultSearchProviderKeyword": "google.com",
  "DefaultSearchProviderSearchURL": "{google:baseURL}search?q={searchTerms}"
}
CHROME_POLICY
    chmod 644 "$policy"
}

ensure() {
    answering && return 0
    setsid "$self" </dev/null >/dev/null 2>&1 &
    for _ in $(seq 1 120); do
        answering && return 0
        sleep 0.25
    done
    echo "The workspace browser did not start" >&2
    return 1
}

case "${1:-}" in
--install)
    install
    exit 0
    ;;
--ensure)
    ensure
    exit
    ;;
esac

browser=$(real_browser)
for argument in "$@"; do
    case "$argument" in
    --user-data-dir | --user-data-dir=*)
        # An explicit profile is a separate browser, e.g. for isolated tests.
        exec "$browser" "$@"
        ;;
    esac
done
mkdir -p "$profile"
exec "$browser" --user-data-dir="$profile" --remote-debugging-port="$port" \
    --no-sandbox --disable-gpu --disable-dev-shm-usage --no-first-run \
    --no-default-browser-check --hide-crash-restore-bubble \
    --force-renderer-accessibility "$@"
