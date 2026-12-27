# Sourced by install.sh: the images and files of the release being installed.
# shellcheck shell=bash

# compose_image FILE SERVICE: the image of a service in a Compose file of ours.
compose_image() {
  awk -v service="  $2:" '
    /^  [^ ]/ { inside = ($0 == service) }
    inside && $1 == "image:" { print $2; exit }
  ' "$1"
}

valid_image() { # NAME@sha256:DIGEST, as a release names its images
  [[ "$1" =~ ^[a-z0-9][A-Za-z0-9.:/_-]*@sha256:[0-9a-f]{64}$ ]]
}

pull_image() { # pull_image LABEL REFERENCE
  local out
  docker image inspect "$2" >/dev/null 2>&1 && return 0
  info "Pulling the $1 image"
  out="$(timeout --foreground -k 10 3600 docker pull "$2" 2>&1)" ||
    die "Could not pull ${2%@*} (${TARGET_VERSION:-${VERSION}}): $(tail -n 1 <<<"${out}")"
}

# The images of the release in RELEASE_DIR that this run needs: "LABEL REFERENCE".
wanted_images() {
  local images=() image
  if with_server; then images+=(backend webapp); fi
  if [[ "${WITH_PROXY}" -eq 1 ]]; then images+=(push-proxy); fi
  for image in "${images[@]}"; do
    printf '%s %s\n' "${image}" "$(json_file "${RELEASE_DIR}/release.json" "images/${image}")"
  done
}

infra_images() {
  local service
  if with_server; then
    for service in db redis gateway; do
      printf '%s %s\n' "${service}" "$(compose_image "${RELEASE_DIR}/compose.yml" "${service}")"
    done
  elif [[ "${WITH_PROXY}" -eq 1 ]]; then
    printf 'gateway %s\n' "$(compose_image "${RELEASE_DIR}/compose.yml" gateway)"
  fi
}

# name_source_release: a source tree names no digests. Pull its images by tag once, keep
# their digests and name the release after everything it consists of, so the same build
# always has the same ID and a different one never.
name_source_release() {
  local images=() image reference digest json="" id
  if with_server; then images+=(backend webapp); fi
  if [[ "${WITH_PROXY}" -eq 1 ]]; then images+=(push-proxy); fi
  for image in "${images[@]}"; do
    reference="${SOURCE_IMAGES}/${image}:${VERSION}"
    info "Pulling the ${image} image"
    digest="$(timeout --foreground -k 10 3600 docker pull "${reference}" 2>&1)" ||
      die "Could not pull ${reference}: $(tail -n 1 <<<"${digest}")"
    digest="$(docker image inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' "${reference}" |
      grep "^${SOURCE_IMAGES}/${image}@" | head -n 1)" || true
    valid_image "${digest}" || die "${reference} has no digest."
    json+=", \"${image}\": \"${digest}\""
  done
  id="src-$({ cd "${RELEASE_DIR}" && find . -type f ! -name SOURCE ! -name release.json -print0 |
    LC_ALL=C sort -z | xargs -0 sha256sum && printf '%s' "${json}"; } | sha256sum | cut -c 1-12)"
  printf '{"schema": 1, "version": "%s", "release": "%s", "commit": "%s", "images": {%s}}\n' \
    "${LOCAL_VERSION}" "${id}" "$(cat "${RELEASE_DIR}/SOURCE")" "${json#, }" >"${RELEASE_DIR}/release.json"
}

is_source_release() { [[ -f "${RELEASE_DIR}/SOURCE" ]]; }

# release_id: the directory below releases/ and, with - for ., the Compose project.
release_id() {
  local id
  id="$(json_file "${RELEASE_DIR}/release.json" release)"
  [[ -n "${id}" ]] || id="$(json_file "${RELEASE_DIR}/release.json" version)"
  printf '%s' "${id}"
}

pull_images() {
  local label reference
  while read -r label reference; do
    valid_image "${reference}" || die "The release names no valid image for ${label}."
    pull_image "${label}" "${reference}"
  done < <(infra_images; wanted_images)
}

# remove_tree DIR: after a crash it is still whole or only left as DIR.partial, which
# nobody uses and the next run removes. Half of a release would pass for a signed one.
remove_tree() {
  if [[ -e "$1" ]]; then
    rm -rf "${1:?}.partial"
    mv -T "$1" "$1.partial"
    flush "${1%/*}"
  fi
  rm -rf "${1:?}.partial"
}

# same_release DIR: it holds the release in RELEASE_DIR.
same_release() {
  release_tree "$1" || return 1
  if is_source_release; then
    # The ID stands for the files and images. The commit may be another one, or unknown
    # because the installer from before releases made the download.
    [[ -f "$1/SOURCE" && "$(json_file "$1/release.json" release)" == "$(release_id)" ]]
  else
    cmp -s "$1/release.json" "${RELEASE_DIR}/release.json"
  fi
}

# place_release ID: the files of RELEASE_DIR into releases/ID, in one step.
place_release() {
  local dir="${RELEASES_DIR}/$1"
  [[ "${RELEASE_DIR}" != "${dir}" ]] || return 0
  rm -rf "${RELEASES_DIR}"/*.partial
  if [[ -e "${dir}" ]]; then
    # The same build; a signed one is complete, or it would not be here.
    if same_release "${dir}"; then return 0; fi
    [[ "$1" != "${FROM}" && "$1" != "$(installed_release)" ]] ||
      die "${dir} differs from the release of the same name. Nothing was changed."
    remove_tree "${dir}"
  fi
  install -d -m 755 "${RELEASES_DIR}"
  cp -a "${RELEASE_DIR}" "${dir}.partial"
  chown -R 0:0 "${dir}.partial"
  chmod 755 "${dir}.partial"
  sync
  mv "${dir}.partial" "${dir}"
  flush "${RELEASES_DIR}"
}

# -- the command on the host ------------------------------------------------------------

# command_is_ours: also of an installation that somebody removed by hand.
command_is_ours() { [[ "$(readlink "${COMMAND}" 2>/dev/null)" == */releases/*/install.sh ]]; }

# point_command: the release in use brings the installer that checks and starts the next
# one. An update needs nothing from a branch.
point_command() {
  local release
  release="$(installed_release)"
  [[ -n "${release}" ]] || return 0
  if [[ -e "${COMMAND}" ]] && ! command_is_ours; then
    warn "${COMMAND} belongs to something else and stays as it is."
  elif install -d -m 755 "${COMMAND%/*}" && ln -sfn "${RELEASES_DIR}/${release}/install.sh" "${COMMAND}.next" &&
    mv -fT "${COMMAND}.next" "${COMMAND}"; then
    return 0
  else
    warn "Could not create ${COMMAND}."
  fi
  info "The installer on this host: $(installer_command)"
}

# installer_command: how to call the installer on this host, for messages.
installer_command() {
  local release
  release="$(installed_release)"
  if command_is_ours && [[ -e "${COMMAND}" ]]; then
    printf 'sudo %s' "${COMMAND##*/}"
  elif [[ -n "${release}" && -x "${RELEASES_DIR}/${release}/install.sh" ]]; then
    printf 'sudo %s/%s/install.sh' "${RELEASES_DIR}" "${release}"
  else
    printf 'curl -fsSL %s | sudo bash -s --' "${INSTALL_URL}"
  fi
}

# kept_releases: the release that serves, the one before it, and every release with a
# worker that still finishes runs.
kept_releases() {
  local project
  json_file "${ACTIVE_FILE}" release
  printf '\n'
  json_file "${ACTIVE_FILE}" previous
  printf '\n'
  [[ "${DOCKER_STATE}" == up ]] || return 0
  for project in $(release_projects); do
    if container_running "$(container_of "${project}" execution)"; then project_release "${project}"; fi
  done
}

# remove_images KEEP...: OpenCuria images that neither a release in KEEP nor a container
# uses.
remove_images() {
  local id release image reference keep=" "
  for release in "$@"; do
    for image in "${OPENCURIA_IMAGES[@]}"; do
      reference="$(release_value "${release}" "images/${image}")"
      [[ -n "${reference}" ]] || continue
      keep+="$(docker image inspect --format '{{.Id}}' "${reference}" 2>/dev/null || true) "
    done
  done
  detect_docker
  for id in "${CP_IMAGES[@]}"; do
    id="$(docker image inspect --format '{{.Id}}' "${id}" 2>/dev/null)" || continue
    [[ "${keep}" != *" ${id} "* && -z "$(list_containers --filter "ancestor=${id}")" ]] || continue
    docker image rm -f "${id}" >/dev/null 2>&1 || true
  done
}
