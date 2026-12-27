#!/usr/bin/env bash
# Writes the exact packages a release of the runner consists of, with their hashes, from
# runner/requirements*.txt. install.sh installs these and nothing else.
#
#   scripts/lock-runner.sh             after a change of the requirements
#   scripts/lock-runner.sh --upgrade   take the newest versions the requirements allow
#
# It needs runner/.venv (scripts/setup-dev.sh). CI fails when it would change a file.

set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../runner"

# The Python versions of Debian 12 and 13, Ubuntu 22.04, 24.04 and 26.04.
PYTHONS=(3.10 3.11 3.12 3.13 3.14)
compile=(.venv/bin/uv pip compile --quiet --no-config --generate-hashes)

for name in requirements-build requirements; do
  "${compile[@]}" --universal --python-version "${PYTHONS[0]}" "$@" \
    --custom-compile-command "scripts/lock-runner.sh" --output-file "${name}.lock" "${name}.txt"
done

# A host builds libvirt-python, which exists as source only. Everything else needs a
# wheel for each of them.
for python in "${PYTHONS[@]}"; do
  "${compile[@]}" --python-version "${python}" --python-platform x86_64-manylinux_2_34 \
    --only-binary :all: --no-binary libvirt-python --output-file /dev/null \
    requirements-build.lock requirements.lock
done
