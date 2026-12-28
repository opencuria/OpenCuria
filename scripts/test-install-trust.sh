# Sourced by test-install.sh: which releases the installer accepts and which one it
# chooses.
# shellcheck shell=bash

SERVER_ARGS=(server --domain oc.example.com --admin-email admin@example.com -y)

# refused TEXT ARGS...: the installer ends with TEXT and version 1.43 keeps serving.
refused() {
  local text="$1"
  shift
  watch_outages
  run "$@"
  expect_status 1
  expect_out "${text}"
  expect_serving 1.43
  expect_no_outage
  expect_not_called "docker pull"
  [[ "$(ls /opt/opencuria/releases)" == 1.43 ]] || fail "files of another release are left"
}

test_curl_into_bash_installs_the_signed_release() {
  set +e
  OUT="$(PATH="${INSTALLER_PATH}" TMPDIR="${INSTALL_TMP}" setsid -w bash -s -- "${SERVER_ARGS[@]}" \
    <"${INSTALLER}" 2>&1)"
  STATUS=$?
  set -e
  expect_status 0
  expect_serving 1.43
  expect_called "releases/main.json"
  expect_called "releases/download/v1.43/release.json.sig"
  expect_called "docker pull ghcr.io/opencuria/backend@sha256:$(digest "backend 1.43")"
  expect_called "docker pull ghcr.io/opencuria/webapp@sha256:$(digest "webapp 1.43")"
  expect_not_called "docker pull ghcr.io/opencuria/backend:"
}

test_update_trusts_only_the_keys_of_the_installed_release() {
  install_server
  pointer main 1.44
  # Whoever controls the branch and the files of a release, but not its key.
  cp "${RELEASES}/v1.44/release.json" "${FAKE}/www/release.json"
  sign_release "${FAKE}/www/release.json" "${INSTALL_TEST_WORK}/other.key"
  refused "The signature of OpenCuria 1.44 is not valid. Nothing was changed." update
  expect_not_called "archive/main.tar.gz"
}

test_new_installation_checks_the_signature() {
  printf 'AAAA' >"${FAKE}/www/release.json.sig"
  run "${SERVER_ARGS[@]}"
  expect_status 1
  expect_out "The signature of OpenCuria 1.43 is not valid."
  expect_no_path /opt/opencuria/.env
  expect_count "${FAKE}/docker/containers" 1
}

test_release_without_its_signature_is_refused() {
  install_server
  pointer main 1.44
  : >"${FAKE}/www/release.json.sig"
  refused "The signature of OpenCuria 1.44 is not valid. Nothing was changed." update
}

test_signed_files_of_another_version_are_refused() {
  install_server
  pointer main 1.44
  # An old release under a new name: signed, but not what the pointer promised.
  cp "${RELEASES}"/v1.43/release.json{,.sig} "${FAKE}/www/"
  refused "The files of OpenCuria 1.44 belong to 1.43. Nothing was changed." update
}

test_changed_archive_is_refused() {
  install_server
  pointer main 1.44
  cp "${RELEASES}/v1.44/opencuria-1.44.tar.gz" "${FAKE}/www/"
  printf 'x' | dd of="${FAKE}/www/opencuria-1.44.tar.gz" bs=1 seek=100 conv=notrunc status=none
  refused "opencuria-1.44.tar.gz does not match the signed release" update
}

test_unreachable_releases_change_nothing() {
  install_server
  touch "${FAKE}/fail/download"
  refused "Could not find out the newest release of main" update
  expect_out "Could not resolve host"
  rm "${FAKE}/fail/download"
  pointer main 1.99
  refused "Could not download OpenCuria 1.99" update
}

test_pointer_can_only_name_versions() {
  local pointer
  install_server
  # A development version is signed as well, but nobody on main asked for one.
  pointer main 1.45-dev.7
  refused "The release pointer of main names no valid version." update
  pointer main 1.46 '["1.45-dev.7"]'
  refused "The release pointer of main names an invalid version." update
  pointer dev 1.46
  refused "The release pointer of dev names no valid version." update --dev
  # shellcheck disable=SC2016
  for pointer in '{"schema": 1, "version": "../../evil"}' '{"schema": 1, "version": "$(touch /root/evil)"}' \
    '{"schema": 1, "version": "1.44", "stops": ["1.44; rm -rf /"]}' \
    '{"schema": 1, "version": "1.44", "withdrawn": ["x"]}' \
    '{"schema": 1, "version": "latest"}' '{"schema": 1}'; do
    printf '%s' "${pointer}" >"${FAKE}/pointers/main.json"
    refused "The release pointer of main names" update
  done
  for pointer in '{"schema": 2, "version": "1.44"}' '<html>' '' '{"schema": 1, "version": "1.44"'; do
    printf '%s' "${pointer}" >"${FAKE}/pointers/main.json"
    refused "is not a release pointer this installer understands." update
  done
  expect_no_path /root/evil
}

test_downgrades_are_refused() {
  install_server
  refused "OpenCuria 1.43 is installed, newer than 1.42. Downgrades are not supported; nothing was changed." \
    update --version 1.42
  pointer main 1.42
  refused "Downgrades are not supported" update
  pointer main 1.44 '[]' '["1.43"]'
  refused "1.43 was withdrawn; the next release will replace it." update --version 1.42
}

# The keys come from the branch, the release from its own files.
test_new_installation_of_a_named_version() {
  local version
  for version in 1.44 1.45-dev.7; do
    reset_host
    run "${SERVER_ARGS[@]}" --version "${version}"
    expect_status 0
    expect_not_called "archive/${version}"
    expect_serving "${version}"
  done
  expect_called "archive/dev.tar.gz"
}

test_withdrawn_versions_are_not_installed() {
  install_server
  pointer main 1.45 '[]' '["1.44"]'
  refused "OpenCuria 1.44 was withdrawn; choose another version. Nothing was changed." \
    update --version 1.44
  run update
  expect_status 0
  expect_serving 1.45
  pointer main 1.46 '["1.46"]' '["1.45", "1.46"]'
  run update
  expect_status 1
  expect_out "OpenCuria 1.46 was withdrawn; choose another version. Nothing was changed."
  # What runs already may still take new settings.
  pointer main 1.44 '[]' '["1.45"]'
  run update --version 1.45
  expect_status 0
  expect_serving 1.45
}

test_a_withdrawn_stop_blocks_the_way() {
  install_server
  pointer main 1.46 '["1.44"]' '["1.44"]'
  refused "Updating to 1.46 requires 1.44 first, which was withdrawn. Try again once another release takes its place. Nothing was changed." update
}

test_update_passes_through_the_stops() {
  install_server
  pointer main 1.46 '["1.40", "1.45", "1.44", "1.47"]'
  watch_outages
  run update
  expect_status 0
  expect_out "On the way to 1.46 this installation passes through 1.44 first"
  expect_out "On the way to 1.46 this installation passes through 1.45 first"
  expect_serving 1.46
  expect_no_outage
  [[ "$(tr '\n' ' ' <"${FAKE}/migrations")" == "1.43 1.44 1.45 1.46 " ]] ||
    fail "migrated with: $(tr '\n' ' ' <"${FAKE}/migrations")"
}

test_new_installation_needs_no_stops() {
  pointer main 1.46 '["1.44", "1.45"]'
  breaks migrate "ProgrammingError"
  run "${SERVER_ARGS[@]}"
  expect_status 1
  expect_no_out "passes through"
  # The attempt left a database of 1.46, which no older version understands.
  run "${SERVER_ARGS[@]}"
  expect_status 0
  expect_no_out "passes through"
  expect_serving 1.46
  [[ "$(cat "${FAKE}/migrations")" == 1.46 ]] || fail "migrated with: $(tr '\n' ' ' <"${FAKE}/migrations")"
}

test_a_skipped_major_version_is_refused() {
  install_server
  pointer main 3.1
  refused "3.1 skips a major version after 1.43 and the pointer of main names no stop in between." update
  pointer main 3.1 '["3.0"]'
  refused "3.0 skips a major version after 1.43 and the pointer of main names no stop in between." update
}

test_old_openssl_is_refused() {
  install_server
  pointer main 1.44
  replace_command openssl <<<'echo "OpenSSL 1.1.1w  11 Sep 2023"'
  refused "This host has OpenSSL 1.1.1w  11 Sep 2023, which cannot check the signature of a release; OpenSSL 3.0 or newer is required. Nothing was changed." update
  replace_command openssl <<<'echo "LibreSSL 3.8.2"'
  refused "This host has LibreSSL 3.8.2, which cannot check the signature of a release" update
}

test_unknown_versions_are_refused_once_releases_are_signed() {
  install_server
  refused "--version feature-x is not a release: pass latest, dev or a version such as 1.43." \
    update --version feature-x
}

test_without_any_key_the_branch_is_installed() {
  local release
  touch "${FAKE}/unsigned"
  run "${SERVER_ARGS[@]}"
  expect_status 0
  expect_called "archive/main.tar.gz"
  expect_not_called "releases/main.json"
  release="$(fake_docker serving)"
  [[ "${release}" =~ ^src-[0-9a-f]{12}$ ]] || fail "the build is called ${release:-nothing}"
  expect_serving "${release}"
  # The same build again is the same release.
  watch_outages
  run update
  expect_status 0
  expect_serving "${release}"
  # Nor does a commit make another one that changes nothing in it, or whose images are
  # not finished.
  cp "${RELEASES}/archive/next-commit.tar.gz" "${FAKE}/www/main.tar.gz"
  run_command update
  expect_status 0
  expect_serving "${release}"
  rm "${FAKE}/www/main.tar.gz"
  # Newer images under the same tag are another build.
  echo 2 >"${FAKE}/tags"
  run update
  expect_status 0
  expect_no_outage
  [[ "$(fake_docker serving)" =~ ^src- && "$(fake_docker serving)" != "${release}" ]] ||
    fail "the new build does not serve"
  # The project's first signed release: its key comes with the branch.
  rm "${FAKE}/unsigned"
  pointer main 1.44 '["1.43"]'
  run update
  expect_status 0
  expect_out "On the way to 1.44 this installation passes through 1.43 first"
  expect_serving 1.44
}

# Between the commit of the keys and the first release that they sign.
test_a_key_without_a_release_installs_the_branch() {
  local release
  touch "${FAKE}/unsigned"
  run "${SERVER_ARGS[@]}"
  release="$(fake_docker serving)"
  rm "${FAKE}"/unsigned "${FAKE}"/pointers/main.json
  run update --version 1.44
  expect_status 1
  expect_out "OpenCuria 1.44 cannot be checked: the project has published no release of main."
  run update
  expect_status 0
  expect_out "The project has published no release of main: installing its branch, which is not signed"
  [[ "$(fake_docker serving)" =~ ^src- && "$(fake_docker serving)" != "${release}" ]] ||
    fail "the build with the keys does not serve"
  # From here on this installation has keys, and takes nothing that they did not sign.
  release="$(fake_docker serving)"
  run update
  expect_status 1
  expect_out "The project has published no release of main. Nothing was changed."
  expect_serving "${release}"
  pointer main 1.43
  run_command update
  expect_status 0
  expect_serving 1.43
}

test_an_unreachable_pointer_never_leads_to_the_branch() {
  touch "${FAKE}/fail/pointers"
  run "${SERVER_ARGS[@]}"
  expect_status 1
  expect_out "Could not find out the newest release of main"
  expect_out "error: 503"
  expect_no_path /opt/opencuria/.env
}

test_signed_installation_never_goes_back_to_a_branch() {
  install_server
  touch "${FAKE}/unsigned"
  pointer main 1.44
  run update
  expect_status 0
  expect_serving 1.44
  rm "${FAKE}/pointers/main.json"
  watch_outages
  run_command update
  expect_status 1
  expect_out "The project has published no release of main. Nothing was changed."
  expect_serving 1.44
  expect_no_outage
  expect_not_called "archive/"
}

test_source_directory_is_installed_with_a_warning() {
  local tree="${INSTALL_TEST_WORK}/unsigned"
  touch "${FAKE}/unsigned"
  run "${SERVER_ARGS[@]}" --source "${tree}"
  expect_status 0
  expect_out "Installing from ${tree}: nobody checks where these files come from."
  expect_not_called "archive/"
  [[ "$(fake_docker serving)" == src-* ]] || fail "the build does not serve"
  run update --source /root/none
  expect_status 1
  expect_out "--source /root/none is not a directory."
  run update --source /root
  expect_status 1
  expect_out "/root is not an OpenCuria source tree (no install.sh)."
}

# Its worker was told not to start again when the other build replaced it.
test_build_that_comes_back_starts_with_the_host() {
  local first="${INSTALL_TEST_WORK}/unsigned" second="${WORK}/second" build
  cp -a "${first}" "${second}"
  echo "# another build" >>"${second}/Caddyfile"
  run "${SERVER_ARGS[@]}" --source "${first}"
  expect_status 0
  build="$(fake_docker serving)"
  run update --source "${second}"
  expect_status 0
  [[ "$(fake_docker serving)" != "${build}" ]] || fail "both are the same build"
  run update --source "${first}"
  expect_status 0
  expect_serving "${build}"
  expect_active_worker "${build}"
  fake_docker reboot
  expect_container "opencuria-${build//./-}-execution-1"
}

# LEGACY(installer-source-handover): what the installer from before releases does with its
# download of the branch.
hand_over_by_old_installer() { # hand_over_by_old_installer TREE ARGS...
  local download="${INSTALL_TMP}/tmp.old" installer="${INSTALLER}"
  cp -a "$1" "${download}"
  shift
  INSTALLER="${download}/install.sh"
  OPENCURIA_INSTALLER_SOURCE="${download}" OPENCURIA_INSTALLER_REMOVE_SOURCE=1 run "$@"
  INSTALLER="${installer}"
  expect_no_path "${download}"
}

test_download_of_an_old_installer_is_used() {
  local release
  touch "${FAKE}/unsigned"
  hand_over_by_old_installer "${INSTALL_TEST_WORK}/unsigned" "${SERVER_ARGS[@]}" --version latest
  expect_status 0
  expect_not_called "archive/"
  release="$(fake_docker serving)"
  [[ "${release}" == src-* ]] || fail "the build does not serve"
  # The old installer does not tell the commit of its download, which an update knows.
  run_command update
  expect_status 0
  expect_called "archive/main.tar.gz"
  expect_serving "${release}"
}

test_old_installer_moves_to_the_signed_release() {
  hand_over_by_old_installer "${INSTALL_TEST_WORK}/signed" "${SERVER_ARGS[@]}" --version latest
  expect_status 0
  expect_not_called "archive/"
  expect_serving 1.43
}
